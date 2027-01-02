import { STEP_KEYS, type Timings } from "@/lib/api";

/**
 * The arithmetic of the time bar. Two rules: a step is never drawn larger than it was, and the
 * five labels always add up to the total that is shown.
 */

export const STEPS = [
  { name: "Name lookup", what: "Finding the server" },
  { name: "Connection", what: "Reaching the server" },
  { name: "Security", what: "Checking the certificate" },
  { name: "Waiting", what: "The site at work" },
  { name: "Reading", what: "Receiving the answer" },
] as const;

const TLS = 2;
const WAIT = 3;
const READ = 4;

export type StepState = "done" | "failed" | "not reached" | "not used";

export interface Part {
  index: number;
  state: StepState;
  /** Where the step starts and how long it is, in percent of the whole. Not rounded to fit. */
  from: number;
  size: number;
  /** Whole milliseconds, for the label. */
  ms: number;
}

export interface Bar {
  parts: Part[];
  /** Whole milliseconds. Equal to the sum of the labels. */
  total: number;
  ticks: { ms: number; at: number }[];
}

/** `failed` is the step that could not be finished, or -1. */
export function timeBar(timings: Timings, failed: number): Bar | null {
  const took = STEP_KEYS.map((key) => timings[key]);
  const end = took.reduce((sum, ms) => sum + ms, 0);
  if (end <= 0 || !Number.isFinite(end)) return null;

  let from = 0;
  const parts = took.map((ms, index): Part => {
    const to = from + ms;
    const part: Part = {
      index,
      state: "done",
      from: (from / end) * 100,
      size: (ms / end) * 100,
      ms: Math.round(to) - Math.round(from),
    };
    // After a redirect the later steps have the times of the requests before.
    if (failed >= 0 && index > failed && ms === 0) part.state = "not reached";
    else if (index === failed) part.state = "failed";
    // http:// has no certificate to check. The steps after it show that it was passed.
    if (index === TLS && index !== failed && ms === 0 && took.slice(WAIT).some((later) => later > 0)) {
      part.state = "not used";
    }
    from = to;
    return part;
  });
  return { parts, total: Math.round(end), ticks: ticks(end) };
}

/** At most five marks, at round numbers, and none so far right that its label would be cut off. */
function ticks(end: number): Bar["ticks"] {
  const quarter = end / 4;
  const power = 10 ** Math.floor(Math.log10(quarter));
  const round = [1, 2, 5, 10].map((n) => n * power).find((n) => n >= quarter) ?? quarter;
  const step = Math.max(1, round);
  const marks = [];
  for (let ms = 0; ms < end * 0.93; ms += step) marks.push({ ms, at: (ms / end) * 100 });
  return marks;
}

/** One sentence that says what the drawing shows. */
export function describe(bar: Bar): string {
  const failed = bar.parts.find((part) => part.state === "failed");
  if (failed) {
    const name = STEPS[failed.index].name.toLowerCase();
    if (bar.parts.some((part) => part.index > failed.index && part.state === "done")) {
      return `The check stopped at ${name}, after a redirect. Each step is the sum over all requests.`;
    }
    return failed.index === READ
      ? `The check stopped at ${name}, the last step.`
      : `The check stopped at ${name}. The steps after it never started.`;
  }
  const seen = bar.parts.filter((part) => part.state === "done");
  const longest = seen.reduce((a, b) => (b.size > a.size ? b : a));
  const name = STEPS[longest.index].name;
  if (longest.size <= 90) {
    return `The longest step was ${name.toLowerCase()}, at ${number(longest.ms)} ms of ${number(bar.total)}.`;
  }
  const others = ["", "one other step", "two other steps", "three other steps", "four other steps"];
  return (
    `${name} took ${number(longest.ms)} of the ${number(bar.total)} ms. ` +
    `The ${others[seen.length - 1].replace("one other step", "other step")} took ` +
    `${number(bar.total - longest.ms)} ms together. ` +
    "They are drawn at their true size, which is why you can hardly see them."
  );
}

export const number = (value: number): string => Math.round(value).toLocaleString("en-US");
