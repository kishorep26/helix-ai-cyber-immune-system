import { STEP_KEYS, type CheckResult, type Problem } from "@/lib/api";
import { timeBar, type Bar } from "@/lib/timing";

/** Turns what the API says into what the page shows. Plain data, no markup. */

/** `ok`, `fail` and `caution` are colours; the word next to them always says the same. */
export type Kind = "ok" | "fail" | "caution" | "none";

export interface Fact {
  label: string;
  /** Shown exactly as they are. They may come from the checked site. */
  values: string[];
  meaning?: string;
  /** Evidence is set in the monospace face. */
  exact?: boolean;
  /** This is what gave the fault away. */
  fault?: boolean;
}

export interface View {
  kind: Kind;
  verdict: string;
  address: string;
  why: string;
  sure: string;
  next: string;
  bar: Bar | null;
  /** Said below the bar, after the sentence about the bar itself. */
  timeNote: string;
  facts: Fact[];
}

const SLOW_MS = 5000;

const BASIS: Record<string, string> = {
  "this exact signal was seen on a real host while building the rule":
    "This exact signal was seen on a real site while the rule was being built.",
  "the app's own health check says so": "The app's own health page says so.",
  "the host documents this signal; it was not seen live while building the rule":
    "The host documents this signal, but it was not seen on a real site while the rule was being built.",
  "only other users have reported this signal; the host does not document it":
    "Only other people have reported this signal. The host does not document it.",
  "no rule matched":
    "That it fails is certain. None of Helix's rules for naming a cause fits what came back, so it does not guess.",
};

export function explain(result: CheckResult, typed: string): View {
  if (result.verdict === "not allowed") return notAllowed(sentence(result.summary), typed);

  const { cause } = result;
  const failed = result.stoppedAt ? STEP_KEYS.indexOf(result.stoppedAt) : -1;
  const bar = result.timings && timeBar(result.timings, failed);
  const view = {
    address: result.address ?? typed,
    bar,
    timeNote: timeNote(result, bar),
    facts: facts(result),
  };
  if (result.verdict === "working") return { ...view, ...working(result) };
  if (result.verdict === "broken") {
    // A circle of redirects has no rule of its own, but what goes wrong is plain to see.
    const circle = result.summary.includes("redirects in a circle");
    const unnamed = cause?.name === "unknown" && !circle;
    const basis = cause && (BASIS[cause.basis] ?? sentence(cause.basis));
    return {
      ...view,
      kind: "fail",
      verdict: "Broken",
      why: `${unnamed ? "Not known. " : ""}${sentence(result.summary)}`,
      sure: circle
        ? "Seen directly: the site kept sending Helix to another address and never to a page."
        : cause
          ? `Confidence: ${cause.confidence}. ${basis}`
          : "",
      next: result.nextStep ?? "",
    };
  }
  return {
    ...view,
    kind: "caution",
    verdict: "Could not check",
    why: sentence(result.summary),
    sure: "This is not a verdict on the site. It may be fine.",
    next:
      result.nextStep ??
      "Open the site in your own browser to see what visitors see, and try Helix again later.",
  };
}

/** Helix has a rule against this address. The API then says nothing about where it leads. */
export function notAllowed(why: string, pasted: string): View {
  const typed = visible(pasted);
  return {
    kind: "none",
    verdict: "Not allowed",
    address: typed,
    why,
    sure: "This is a rule, not a finding. Helix only asks for public addresses, so that nobody can use it to reach into a private network.",
    next: "Paste the address your visitors use, such as the one your host gave you when you published the site.",
    bar: null,
    timeNote: "Nothing was measured, because Helix stopped at its own rule.",
    facts: [
      { label: "Address", values: [typed], exact: true },
      {
        label: "Rule",
        values: ["Public addresses only"],
        meaning:
          "Private networks, bare numbers such as 127.0.0.1, and unusual ports are refused.",
      },
    ],
  };
}

function working(result: CheckResult): Pick<View, "kind" | "verdict" | "why" | "sure" | "next"> {
  const words = { kind: "ok", verdict: "Working" } as const;
  const total = result.timings ? Object.values(result.timings).reduce((a, b) => a + b, 0) : 0;
  const slow = total >= SLOW_MS;
  const failedFirst = result.failedTries > 0;
  if (!slow && !failedFirst) {
    return {
      ...words,
      why: "The site answered as it should.",
      sure: `Seen directly: a complete answer with status ${result.status}. Helix does not read the page like a person, so look at it yourself if something seems off.`,
      next: "Nothing to fix. If visitors still report trouble, ask them which page it was. Helix checked only this address, from one place.",
    };
  }
  const seconds = (total / 1000).toFixed(1);
  if (!slow) {
    return {
      ...words,
      why: "It works now, but the first try failed.",
      sure: "Both tries were seen directly. Why the first one failed is not known.",
      next: "One bad moment is not an outage. If it happens again, read the app's logs for the time of the check.",
    };
  }
  const render = isOnRender(result.address);
  return {
    ...words,
    why: failedFirst
      ? `It works now, but the first try failed and the second took ${seconds} seconds.`
      : `It works, but it took ${seconds} seconds to answer.`,
    sure: render
      ? "The delay was seen directly. The reason was not. Free Render services go to sleep when nobody visits, and a slow start like this fits that, but nothing in the answer says so."
      : "The delay was seen directly. The reason was not, and nothing in the answer names it.",
    next: render
      ? "Open the site again. If it is fast now, it was probably asleep. Check on Render which plan it uses: a paid service does not sleep."
      : "Open the site again. If it is fast now, it may have been asleep. If it is still slow, read the app's logs for what takes so long.",
  };
}

function isOnRender(address: string | null): boolean {
  return /^https?:\/\/[^/?#]+\.onrender\.com(?:[:/?#]|$)/i.test(address ?? "");
}

function timeNote(result: CheckResult, bar: Bar | null): string {
  if (!bar) return "No times were recorded for this check, so there is nothing to draw.";
  const notes = [];
  const stopped = bar.parts.some((part) => part.state === "failed");
  if (result.verdict === "broken" && !stopped && (result.status ?? 0) >= 400) {
    notes.push("Every step finished. The fault is not speed: what came back was an error.");
  }
  if (result.finalAddress && result.finalAddress !== result.address) {
    notes.push("The site redirected, so each step is the sum over all its requests.");
  }
  if (bar.parts.some((part) => part.state === "not used")) {
    notes.push("The address starts with http://, so there was no certificate to check.");
  }
  return notes.join(" ");
}

function facts(result: CheckResult): Fact[] {
  const broken = result.verdict === "broken";
  const certificate = result.evidence.filter((line) => /^TLS\S*, certificate from /.test(line));
  const answer = result.evidence.find((line) => line.startsWith(`status ${result.status}`));
  const clues = result.evidence.filter((line) => !certificate.includes(line) && line !== answer);
  const list: Fact[] = [];
  if (clues.length) {
    list.push({
      label: result.cause && result.cause.name !== "unknown" ? "What gave it away" : "What happened",
      values: clues,
      exact: true,
      fault: broken,
    });
  }
  if (result.status !== null) {
    list.push({
      label: "Answer",
      values: [answer?.replace("status ", "") ?? String(result.status)],
      meaning: meaningOf(result.status),
      fault: broken && result.status >= 400,
    });
  }
  if (result.address) {
    list.push({ label: "Request", values: [`GET ${result.address}`], exact: true });
  }
  if (result.finalAddress && result.finalAddress !== result.address) {
    list.push({ label: "Redirected to", values: [result.finalAddress], exact: true });
  }
  if (result.tries > 0) list.push(tries(result));
  else if (result.note) list.push({ label: "Note", values: [sentence(result.note)] });
  if (certificate.length) list.push({ label: "Certificate", values: certificate });
  list.push({ label: "Checked", values: [inUtc(result.checkedAt)] });
  return list;
}

function tries({ verdict, tries: all, failedTries: failed, note }: CheckResult): Fact {
  const values = {
    working: `${all - failed} of ${all} passed`,
    broken: `${failed} of ${all} failed`,
  } as Partial<Record<string, string>>;
  const meaning = [
    note ? sentence(note) : verdict === "working" ? "One good answer is enough." : "",
    all > 1 ? "The times shown are from the last try." : "",
  ];
  return {
    label: "Tries",
    values: [values[verdict] ?? `${all}, without a usable answer`],
    meaning: meaning.filter(Boolean).join(" ") || undefined,
  };
}

function meaningOf(status: number): string {
  const known: Record<number, string> = {
    200: "the page was found and sent",
    401: "the site wants a login",
    403: "the site turned the request away",
    404: "the page was not found",
    429: "the site got too many requests",
    500: "the app itself ran into an error",
    502: "a server in front of the app got no usable answer from it",
    503: "the service is not available",
    504: "a server in front of the app waited too long for it",
  };
  const group =
    status < 300
      ? "the request worked"
      : status < 400
        ? "the site points to another address"
        : status < 500
          ? "the site did not accept the request"
          : "something failed on the site's side";
  return `Status ${status} means ${known[status] ?? group}.`;
}

/** What was pasted, with a mark for characters that hide or that turn the text around them. */
export function visible(text: string): string {
  return text.replace(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu, "\uFFFD");
}

/** A capital at the start and a full stop at the end. The engine sends neither in some places. */
export function sentence(text: string): string {
  const start = text.charAt(0).toUpperCase() + text.slice(1);
  return /[.!?]$/.test(start) ? start : `${start}.`;
}

/** "2027-01-01 01:08:47 UTC", or the text itself if it is not a time. */
export function inUtc(iso: string): string {
  const time = new Date(iso);
  if (Number.isNaN(time.getTime())) return iso;
  return `${time.toISOString().slice(0, 19).replace("T", " ")} UTC`;
}

export interface Refusal {
  title: string;
  what: string;
  next: string;
}

export function refusal(problem: Problem, now = new Date()): Refusal {
  const when = again(problem.retryAt, now);
  switch (problem.code) {
    case "visitor_limit":
      return {
        title: "You have used your checks for now",
        what: `${problem.message || "Too many requests came from your network in a short time."} The limit keeps Helix free, and gentle on other people's sites.`,
        next: `${when} Nothing was sent to the site.`,
      };
    case "site_limit":
      return {
        title: "This site was checked often just now",
        what: problem.message,
        next: when,
      };
    case "daily_limit":
      return {
        title: "All checks are used up for now",
        what: problem.message,
        next: `${when} To check now, run Helix on your own computer.`,
      };
    case "busy":
      return {
        title: "Helix is busy",
        what: problem.message || "Helix is checking other sites right now.",
        next: "Try again shortly. What you typed is still there.",
      };
    case "opted_out":
      return {
        title: "This site asked Helix to stay away",
        what: problem.message || "The owner of this site has told Helix not to visit it.",
        next: "If it is your site, “About the checks” explains how to change that.",
      };
    case "paused":
      return {
        title: "Helix is paused",
        what: "No checks are made until it is switched on again. This says nothing about your site.",
        next: "Come back later, or run Helix on your own computer.",
      };
    case "offline":
      return {
        title: "You seem to be offline",
        what: "This page could not reach Helix from your device. This says nothing about your site.",
        next: "Check your own connection, then press “Check this site” again.",
      };
    default:
      return {
        title: "Helix itself is not working",
        what: "The page loaded, but the part that does the checking did not answer as it should. This says nothing about your site.",
        next: "Try again in a few minutes. What you typed is still there.",
      };
  }
}

/** When to try again, in the visitor's own time. */
export function again(retryAt: string | null, now: Date): string {
  const time = new Date(retryAt ?? "");
  if (Number.isNaN(time.getTime())) return "Try again later.";
  const minutes = Math.max(1, Math.ceil((time.getTime() - now.getTime()) / 60_000));
  const hours = Math.round(minutes / 60);
  const wait =
    minutes === 1 ? "a minute" : minutes < 90 ? `${minutes} minutes` : `about ${hours} hours`;
  const clock = time.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return `Try again in ${wait}, at ${clock} your time.`;
}

/** Where the checks come from, in words. Vercel names its regions with short codes. */
export function place(region: string | null): string | null {
  if (region === "iad1") return "Virginia, USA";
  return region && region !== "…" ? `the region “${region}”` : region;
}
