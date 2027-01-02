import type { CheckResult, Problem } from "@/lib/api";
import { again, refusal, sentence, type Kind, type Refusal } from "@/lib/explain";
import type {
  Channel,
  ChannelKind,
  Day,
  Incident,
  IncidentEvent,
  Look,
  WatchFacts,
  WatchState,
} from "@/lib/watching";

/** All words about watching. Plain data, no markup. */

export const STATE: Record<WatchState, { word: string; kind: Kind }> = {
  working: { word: "Working", kind: "ok" },
  broken: { word: "Broken", kind: "fail" },
  could_not_check: { word: "Could not check", kind: "caution" },
  no_data: { word: "No data", kind: "none" },
  no_checks_yet: { word: "No checks yet", kind: "none" },
  paused: { word: "Paused", kind: "none" },
  ended: { word: "Ended", kind: "none" },
};

export const SERVICE: Record<ChannelKind, string> = {
  ntfy: "ntfy",
  discord: "Discord",
  slack: "Slack",
};

// --- Times ----------------------------------------------------------------------------------

const DAY_MS = 86_400_000;
const DAYS_SHOWN = 90;
const EXPIRES_SOON_MS = 7 * DAY_MS;

const inWords = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "long",
  year: "numeric",
  timeZone: "UTC",
});
/** "2 January 2027" */
export const onDay = (iso: string): string => inWords.format(new Date(iso));
/** "19:30 UTC" */
export const clock = (iso: string): string => `${new Date(iso).toISOString().slice(11, 16)} UTC`;
/** "2 January 2027, 19:30 UTC" */
export const at = (iso: string): string => `${onDay(iso)}, ${clock(iso)}`;

export const some = (number: number, one: string, more = `${one}s`): string =>
  `${number} ${number === 1 ? one : more}`;

function span(from: string, to: string): string {
  const minutes = Math.max(1, Math.round((Date.parse(to) - Date.parse(from)) / 60_000));
  if (minutes < 90) return some(minutes, "minute");
  const hours = Math.round(minutes / 60);
  return hours < 36 ? some(hours, "hour") : some(Math.round(hours / 24), "day");
}

export const endsSoon = (watch: WatchFacts, now = Date.now()): boolean =>
  watch.state !== "ended" && Date.parse(watch.endsAt) - now <= EXPIRES_SOON_MS;

// --- A watch --------------------------------------------------------------------------------

/** What stands under the state, on both pages. */
export function aboutState(watch: WatchFacts & { lastResult?: CheckResult | null }): string {
  const open = watch.incidents.find((incident) => !incident.closedAt);
  const lost = open ? " It was broken when Helix could last tell. How that went on is not known." : "";
  switch (watch.state) {
    case "working":
      return open
        ? "It answers again. Helix closes the open incident after two good answers in a row."
        : "No open incident.";
    case "broken":
      return watch.lastResult ? sentence(watch.lastResult.summary) : brokenNow(watch, open);
    case "could_not_check":
      return `Helix looked, but could not tell whether the site works. The site may be fine.${lost}`;
    case "no_data":
      return `There was no check for an hour, so Helix cannot say whether the site works. That says nothing about the site.${lost}`;
    case "no_checks_yet":
      return "Helix looks at the next round, within about 45 minutes.";
    case "paused":
      return `The checks were paused${watch.pausedAt ? ` on ${at(watch.pausedAt)}` : ""}. Until they go on, Helix does not know how the site is doing.${lost}`;
    case "ended":
      return `${ENDED[watch.endedBecause ?? "time"]}${lost}`;
  }
}

/** Each cause is told once in an incident, so the newest one may not be that of the last check. */
function brokenNow({ checkedAt }: WatchFacts, open?: Incident): string {
  const newest = open?.events.at(-1);
  if (!open || !newest) return "The last check failed.";
  return open.events.length === 1 || newest.at === checkedAt
    ? sentence(newest.summary)
    : `The last check failed. Helix has named ${open.events.length} causes in this incident. The newest: ${sentence(newest.summary)}`;
}

const ENDED = {
  time: "Helix does not watch this site any more. A watch ends after 90 days unless it is renewed.",
  opted_out:
    "Helix does not watch this site any more, because the owner of the site asked it to stay away.",
  place:
    "Helix does not watch this site any more. The watch had no confirmed channel for alerts, and all places were taken, so its place went to another one.",
  robots:
    "Helix does not watch this site any more, because the site's robots.txt file has a rule for helix-watcher that does not allow it.",
};

// --- Incidents ------------------------------------------------------------------------------

export function incidentTitle({ openedAt, closedAt }: Incident, state: WatchState): string {
  if (closedAt) return `Failing for about ${span(openedAt, closedAt)}`;
  if (state === "broken") return "Failing at the last check";
  return state === "working" ? "Not closed yet" : "How it went on is not known";
}

export const incidentState = ({ closedAt }: Incident, state: WatchState) =>
  closedAt ? { word: "Working again", kind: "ok" as Kind } : STATE[state];

/** What was wrong, in the words of the last event that names it. */
export const incidentCause = ({ events }: Incident): string =>
  events.findLast((event) => event.kind !== "recovered")?.summary ?? "";

export function incidentTimes({ openedAt, closedAt }: Incident): string {
  const end = closedAt && (onDay(closedAt) === onDay(openedAt) ? clock(closedAt) : at(closedAt));
  return end
    ? `Seen broken on ${at(openedAt)}, and working at ${end}. These are the times when Helix looked. The fault may have started earlier, and ended sooner, than it saw.`
    : `First seen broken on ${at(openedAt)}. That is when Helix looked. The fault may have started earlier.`;
}

/** The address of the page of an incident. An incident has no id, so its first time names it. */
export const incidentPath = (publicId: string, { openedAt }: Incident): string =>
  `/status/${publicId}/${Date.parse(openedAt) / 1000}`;

export const EVENT: Record<IncidentEvent["kind"], { word: string; kind: Kind }> = {
  opened: { word: "Broken", kind: "fail" },
  new_cause: { word: "Still broken, for another reason", kind: "fail" },
  recovered: { word: "Working again", kind: "ok" },
};

export function causeOf({ cause }: IncidentEvent): string | null {
  if (!cause) return null;
  return cause.name === "unknown" ? "Cause: not known." : `Confidence: ${cause.confidence}.`;
}

// --- The last 90 days -----------------------------------------------------------------------

export type DayLook = "good" | "bad" | "unsure" | "blank";

/** One mark for each of the last 90 days in UTC, today last. A day without a check stays blank. */
export function lastDays(days: Day[], now = new Date()): { day: string; look: DayLook }[] {
  const known = new Map(days.map((day) => [day.day, day]));
  return Array.from({ length: DAYS_SHOWN }, (_, index) => {
    const date = new Date(now.getTime() - (DAYS_SHOWN - 1 - index) * DAY_MS);
    const day = date.toISOString().slice(0, 10);
    const seen = known.get(day);
    return { day, look: !seen ? "blank" : lookOf(seen) };
  });
}
const lookOf = (day: Day): DayLook =>
  day.broken ? "bad" : day.working ? "good" : day.could_not_check ? "unsure" : "blank";

export function aboutDays(marks: { look: DayLook }[]): string {
  const number = (look: DayLook) => marks.filter((mark) => mark.look === look).length;
  const [bad, unsure, blank] = [number("bad"), number("unsure"), number("blank")];
  const seen = marks.length - blank;
  if (!seen) return "Helix has no checks from these days, so there is nothing to show.";
  return [
    seen === 1
      ? `Helix looked on 1 day and ${bad ? "saw the site broken at least once" : "did not see the site broken"}.`
      : `Helix looked on ${seen} days and saw the site broken on ${bad || "none"} of them.`,
    unsure && `On ${some(unsure, "day")} it could never tell.`,
    blank &&
      `The ${blank === 1 ? "other day is" : `other ${blank} days are`} blank because nobody was looking. They do not count as working days.`,
  ]
    .filter(Boolean)
    .join(" ");
}

export const countsOf = (day: Day): string =>
  (["working", "broken", "could_not_check"] satisfies Look[])
    .filter((look) => day[look])
    .map((look) => `${some(day[look], "check")}: ${STATE[look].word.toLowerCase()}`)
    .join(", ");

// --- Channels -------------------------------------------------------------------------------

export const CHANNEL_STATE: Record<Channel["state"], { word: string; kind: Kind }> = {
  waiting: { word: "Waiting for its code", kind: "caution" },
  active: { word: "Confirmed", kind: "ok" },
  off: { word: "Switched off", kind: "fail" },
};

export function aboutChannel(channel: Channel): string {
  const service = SERVICE[channel.kind];
  if (channel.state === "waiting") {
    return channel.kind === "ntfy"
      ? "No alerts go there until you type the code. If you did not subscribe to its name yet, remove it and add a new one, because Helix shows the name only once."
      : "No alerts go there until you type the code.";
  }
  const last = channel.lastDeliveryAt
    ? `Last message: ${at(channel.lastDeliveryAt)}.`
    : "No alert sent yet.";
  if (channel.state === "off") {
    return `${service} said that this channel is gone, or Helix can no longer read its key. It cannot be switched on again: remove it, and add a new one. ${last}`;
  }
  const { lastDeliveryAt, lastFailureAt } = channel;
  const failed =
    lastFailureAt && (!lastDeliveryAt || Date.parse(lastFailureAt) > Date.parse(lastDeliveryAt));
  return failed
    ? `The newest alert did not get through, on ${at(lastFailureAt)}. ${lastDeliveryAt ? last : "None has arrived yet."}`
    : last;
}

/** "Discord", or "Discord 2" when it is not the only one of its kind. */
export function channelName(channel: Channel, all: Channel[]): string {
  const same = all.filter((other) => other.kind === channel.kind);
  const place = same.length > 1 ? ` ${same.indexOf(channel) + 1}` : "";
  return SERVICE[channel.kind] + place;
}

// --- When it does not work ------------------------------------------------------------------

/** What happened and what to do, for every answer that is not the one that was asked for. */
export function watchRefusal(problem: Problem, now = new Date()): Refusal {
  const { code, message } = problem;
  const say = (title: string, what: string, next: string) => ({ title, what, next });
  switch (code) {
    case "bad_request":
      return say("Helix could not read that", message, "Check what you typed, and try again.");
    case "address_not_allowed":
      return say("Helix cannot watch this address", message, "Use the address that your visitors use.");
    case "address_has_secret":
      return say("This address may hold a secret", message, "Or use another page that anyone can open.");
    case "robots_refused":
      return say(
        "This site does not want to be watched",
        message,
        "If it is your site, change that rule and start again. You can still check the site once.",
      );
    case "opted_out":
      return say(
        "This site asked Helix to stay away",
        message,
        "If it is your site, “About the checks” explains how to change that.",
      );
    case "watches_full":
      return say(
        "All places are taken",
        message,
        "A place opens when somebody's watch ends. There is no waiting list, and Helix cannot say when that will be.",
      );
    case "site_watches_full":
      return say(
        "This site is watched enough",
        message,
        "Try again when one of them has ended. Helix cannot say when that will be.",
      );
    case "watch_limit":
      return say("You have started enough watches for now", message, again(problem.retryAt, now));
    case "link_not_valid":
      return say(
        "This link does not open a watch",
        message ||
          "A part of the link is missing. It ends with a # sign and a code of 64 letters and digits.",
        "Look for the newest link you saved. A lost link cannot be recovered, but you can start a new watch.",
      );
    case "not_found":
      return say(
        "There is no status page here",
        "The link may be mistyped, or the watch was deleted.",
        "Ask the person who gave you the link for a new one.",
      );
    case "watch_ended":
      return say("This watch has ended", "Helix does not check the site any more.", "Renew the watch first.");
    case "no_such_channel":
      return say("This channel is gone", "It was removed, or Helix can no longer read its key.", "Add it again.");
    case "channels_full":
      return say("There is no room for another channel", message, "Then add the new one.");
    case "webhook_not_valid":
      return say("That is not a webhook address", message, "Nothing was saved.");
    case "channel_refused":
      return say("The code could not be delivered", message, "No alerts go there until a code arrives.");
    case "code_limit":
      return say("No more codes for now", "Too many codes were sent in the last 24 hours.", again(problem.retryAt, now));
    case "code_wrong":
      return say("Wrong code", message, "Use the code from the newest message.");
    case "code_expired":
      return say(
        "This code does not work any more",
        "A code is good for 15 minutes and 5 tries.",
        "Press “Send a new code”.",
      );
    case "watching_off":
      return say(
        "Helix does not watch sites at the moment",
        "Watching is switched off for everyone. This says nothing about any site.",
        "Try again another day. You can still check a site once.",
      );
    case "paused":
      return say(
        "Helix is paused",
        "Until it goes on, it checks no site and sends no message. You can still look at a watch, renew it or delete it.",
        "Try again later.",
      );
    case "offline":
      return say(
        "You seem to be offline",
        "This page could not reach Helix from your device. This says nothing about any site.",
        "Check your own connection, then try again.",
      );
    case "unavailable":
      return say(
        "Helix itself is not working",
        "The page loaded, but the service behind it did not answer as it should. This says nothing about any site.",
        "Try again in a few minutes.",
      );
    default:
      return refusal(problem, now);
  }
}
