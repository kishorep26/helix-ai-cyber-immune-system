/**
 * This file and `watching.ts` are the only ones that know how the API looks. Everything they return
 * has been checked, so the pages never meet a missing or odd value. `watching.ts` is apart because
 * the home page does not load it.
 */

/** Shows the API that a request comes from this page. Other sites cannot send it. */
const HEADERS = { "Content-Type": "application/json", "X-Helix-Client": "web" };
/** Longer than the slowest check, which is a sleeping free service on Render. */
export const CHECK_TIMEOUT_MS = 150_000;
export const SHORT_TIMEOUT_MS = 30_000;

export const VERDICTS = ["working", "broken", "could not check", "not allowed"] as const;
export type Verdict = (typeof VERDICTS)[number];

export const STEP_KEYS = ["lookup", "connect", "tls", "wait", "read"] as const;
export type StepKey = (typeof STEP_KEYS)[number];
export type Timings = Record<StepKey, number>;

export interface Cause {
  name: string;
  confidence: string;
  basis: string;
}

/** What the engine found out. Parts of the texts come from the checked site: show them as text. */
export interface CheckResult {
  verdict: Verdict;
  summary: string;
  cause: Cause | null;
  nextStep: string | null;
  note: string | null;
  evidence: string[];
  address: string | null;
  finalAddress: string | null;
  status: number | null;
  timings: Timings | null;
  /** The step that could not be finished, or null when every step was. */
  stoppedAt: StepKey | null;
  tries: number;
  failedTries: number;
  checkedAt: string;
}

const CODES = [
  "bad_request",
  "address_not_allowed",
  "opted_out",
  "visitor_limit",
  "site_limit",
  "daily_limit",
  "busy",
  "paused",
  "unavailable",
  // Only for watching.
  "watching_off",
  "address_has_secret",
  "robots_refused",
  "watches_full",
  "site_watches_full",
  "watch_limit",
  "link_not_valid",
  "watch_ended",
  "not_found",
  "no_such_channel",
  "channels_full",
  "webhook_not_valid",
  "channel_refused",
  "code_limit",
  "code_wrong",
  "code_expired",
] as const;
/** What the API can answer, and "offline", which only the page can know. */
export type ProblemCode = (typeof CODES)[number] | "offline";

/** Why there is no result. `message` is the API's own explanation, or empty. */
export interface Problem {
  code: ProblemCode;
  message: string;
  retryAt: string | null;
}

export type Answer<T> = { ok: true; value: T } | { ok: false; problem: Problem };

export type CheckAnswer =
  | { ok: true; result: CheckResult; reused: boolean }
  | { ok: false; problem: Problem };

export interface About {
  userAgent: string;
  region: string | null;
  visitorPerTenMinutes: number;
  visitorPerDay: number;
  sitePerTenMinutes: number;
  serverPerTenMinutes: number;
  atOnce: number;
  visitorAtOnce: number;
  sleepingAtOnce: number;
  everyonePerDay: number;
  sameResultSeconds: number;
  secondsPerTry: number;
  secondsInTotal: number;
  secondsBeforeSecondTry: number;
  secondsInTotalForSleepingSites: number;
  maxRedirects: number;
  maxPageKilobytes: number;
  /** False while Helix has no lasting memory, and forgets opt-outs when it restarts. */
  optOutLasts: boolean;
  /** Null while Helix watches no sites. Then no page says a word about watching. */
  watching: WatchingLimits | null;
}

export interface WatchingLimits {
  most: number;
  perSite: number;
  visitorPerDay: number;
  channelsPerWatch: number;
}

export interface OptOut {
  /** Helix found a clear wish in the file and followed it. */
  changed: boolean;
  message: string;
}

export type Json = Record<string, unknown>;

export class WrongShape extends Error {}

const isObject = (value: unknown): value is Json =>
  typeof value === "object" && value !== null && !Array.isArray(value);

export function object(value: unknown): Json {
  if (!isObject(value)) throw new WrongShape();
  return value;
}
export function text(value: unknown): string {
  if (typeof value !== "string") throw new WrongShape();
  return value;
}
export function count(value: unknown): number {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0) throw new WrongShape();
  return value;
}
export const optional = <T>(value: unknown, read: (value: unknown) => T): T | null =>
  value === null || value === undefined ? null : read(value);

/** How long each step took, and the one that failed. */
export function readSteps(raw: Json): Pick<CheckResult, "timings" | "stoppedAt"> {
  return {
    timings: optional(raw.timings_ms, (timings) => {
      const from = object(timings);
      return Object.fromEntries(STEP_KEYS.map((key) => [key, count(from[key])])) as Timings;
    }),
    stoppedAt: STEP_KEYS.find((key) => key === raw.stopped_at) ?? null,
  };
}

export function readResult(value: unknown): CheckResult {
  const raw = object(value);
  const verdict = VERDICTS.find((known) => known === raw.verdict);
  if (!verdict || !Array.isArray(raw.evidence)) throw new WrongShape();
  return {
    verdict,
    summary: text(raw.summary),
    cause: optional(raw.cause, (cause) => {
      const { name, confidence, basis } = object(cause);
      return { name: text(name), confidence: text(confidence), basis: text(basis) };
    }),
    nextStep: optional(raw.next_step, text),
    note: optional(raw.note, text),
    evidence: raw.evidence.map(text),
    address: optional(raw.address, text),
    finalAddress: optional(raw.final_address, text),
    status: optional(raw.status, count),
    ...readSteps(raw),
    tries: count(raw.tries),
    failedTries: count(raw.failed_tries),
    checkedAt: text(raw.checked_at),
  };
}

export function readAbout(value: unknown): About {
  const raw = object(value);
  const limits = object(raw.limits);
  const seconds = object(raw.seconds);
  return {
    userAgent: text(raw.user_agent),
    region: optional(raw.region, text),
    visitorPerTenMinutes: count(limits.visitor_per_10_minutes),
    visitorPerDay: count(limits.visitor_per_day),
    sitePerTenMinutes: count(limits.site_per_10_minutes),
    serverPerTenMinutes: count(limits.server_per_10_minutes),
    atOnce: count(limits.at_once),
    visitorAtOnce: count(limits.visitor_at_once),
    sleepingAtOnce: count(limits.sleeping_at_once),
    everyonePerDay: count(limits.everyone_per_day),
    sameResultSeconds: count(limits.same_result_for_seconds),
    secondsPerTry: count(seconds.per_try),
    secondsInTotal: count(seconds.in_total),
    secondsBeforeSecondTry: count(seconds.before_second_try),
    secondsInTotalForSleepingSites: count(seconds.in_total_for_sleeping_sites),
    maxRedirects: count(raw.max_redirects),
    maxPageKilobytes: count(raw.max_page_kilobytes),
    optOutLasts: object(raw.opt_out).lasting === true,
    watching: readWatching(raw.watching),
  };
}

/** A service from before watching says nothing about it. That counts as off. */
function readWatching(value: unknown): WatchingLimits | null {
  if (!isObject(value) || value.on !== true) return null;
  return {
    most: count(value.most),
    perSite: count(value.per_site),
    visitorPerDay: count(value.visitor_per_day),
    channelsPerWatch: count(value.channels_per_watch),
  };
}

function readProblem(value: unknown): Problem {
  const error = isObject(value) && isObject(value.error) ? value.error : {};
  const known = CODES.find((code) => code === error.code);
  return {
    code: known ?? "unavailable",
    message: known && typeof error.message === "string" ? error.message : "",
    retryAt: typeof error.retry_at === "string" ? error.retry_at : null,
  };
}

export const problem = (code: ProblemCode): Problem => ({ code, message: "", retryAt: null });

/** Sends one request. Every way in which that can go wrong comes back as a Problem. */
export async function ask<T>(
  path: string,
  init: RequestInit,
  timeout: number,
  read: (body: unknown) => T,
): Promise<Answer<T>> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      credentials: "omit",
      signal: AbortSignal.timeout(timeout),
    });
  } catch {
    return { ok: false, problem: problem(navigator.onLine ? "unavailable" : "offline") };
  }
  try {
    const body: unknown = await response.json();
    return response.ok
      ? { ok: true, value: read(body) }
      : { ok: false, problem: readProblem(body) };
  } catch {
    // Not from the API. In front of it is a firewall, which also refuses too many requests.
    return { ok: false, problem: problem(response.status === 429 ? "visitor_limit" : "unavailable") };
  }
}

export const post = (body: Json): RequestInit => ({
  method: "POST",
  headers: HEADERS,
  body: JSON.stringify(body),
});

export async function checkAddress(address: string): Promise<CheckAnswer> {
  const answer = await ask("/api/check", post({ address }), CHECK_TIMEOUT_MS, (body) => {
    const raw = object(body);
    return { result: readResult(raw.result), reused: raw.reused === true };
  });
  return answer.ok ? { ok: true, ...answer.value } : answer;
}

/** Asks Helix to read the file in which a site's owner says whether it may visit. */
export async function optOut(host: string): Promise<Answer<OptOut>> {
  return ask("/api/opt-out", post({ host }), SHORT_TIMEOUT_MS, (body) => {
    const raw = object(body);
    return { changed: raw.changed === true, message: text(raw.message) };
  });
}

/** The limits in force, or null when Helix cannot be reached. */
export async function readLimits(): Promise<About | null> {
  const answer = await ask("/api/about", {}, SHORT_TIMEOUT_MS, readAbout);
  return answer.ok ? answer.value : null;
}
