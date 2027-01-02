/**
 * What the API says about watches. Every text is cleaned of characters that hide or that turn the
 * text around them, because parts of it come from sites nobody has vetted.
 *
 * The token of a watch is passed on in one header. It is never part of an address, a message or
 * anything that is kept.
 */
import {
  CHECK_TIMEOUT_MS,
  SHORT_TIMEOUT_MS,
  WrongShape,
  ask,
  count,
  object,
  optional,
  post,
  problem,
  readResult,
  readSteps,
  text,
  type Answer,
  type CheckResult,
  type Json,
} from "@/lib/api";
import { visible } from "@/lib/explain";

export const LOOKS = ["working", "broken", "could_not_check"] as const;
/** What one look at a site can find. */
export type Look = (typeof LOOKS)[number];

const STATES = [...LOOKS, "no_data", "no_checks_yet", "paused", "ended"] as const;
export type WatchState = (typeof STATES)[number];

const ENDINGS = ["time", "opted_out", "robots", "place"] as const;
const EVENTS = ["opened", "new_cause", "recovered"] as const;

export const KINDS = ["ntfy", "discord", "slack"] as const;
export type ChannelKind = (typeof KINDS)[number];
const CHANNEL_STATES = ["waiting", "active", "off"] as const;

export interface IncidentEvent {
  at: string;
  kind: (typeof EVENTS)[number];
  cause: { name: string; confidence: string } | null;
  summary: string;
  /** Only on the private page. */
  nextStep: string | null;
  /** Empty on the public page. */
  evidence: string[];
}

export interface Incident {
  openedAt: string;
  closedAt: string | null;
  events: IncidentEvent[];
}

/** What both pages say about a watch. */
export interface WatchFacts {
  host: string;
  state: WatchState;
  checkedAt: string | null;
  endsAt: string;
  endedBecause: (typeof ENDINGS)[number] | null;
  pausedAt: string | null;
  incidents: Incident[];
}

export interface Channel {
  id: string;
  kind: ChannelKind;
  state: (typeof CHANNEL_STATES)[number];
  lastDeliveryAt: string | null;
  lastFailureAt: string | null;
}

export interface Watch extends WatchFacts {
  publicId: string;
  address: string;
  nextCheckAbout: string | null;
  dataDeletedAt: string;
  lastResult: CheckResult | null;
  channels: Channel[];
}

export interface Check extends Pick<CheckResult, "timings" | "stoppedAt"> {
  at: string;
  verdict: Look;
}

export interface Day extends Record<Look, number> {
  /** "2027-01-02", a day in UTC. */
  day: string;
}

export interface Status extends WatchFacts {
  results: Check[];
  days: Day[];
  lastRoundAt: string | null;
}

export interface AddedChannel {
  channel: { id: string; kind: ChannelKind };
  /** Only for ntfy, and only in this one answer. */
  topic: string | null;
}

const TOKEN = /^[0-9a-f]{64}$/;
const PUBLIC_ID = /^[0-9a-f]{32}$/;

/** The token in the part of an address after `#`, or null if that is not one. */
export function tokenIn(fragment: string): string | null {
  const token = fragment.replace(/^#/, "").trim();
  return TOKEN.test(token) ? token : null;
}

// --- Reading --------------------------------------------------------------------------------

const words = (value: unknown) => visible(text(value));
function time(value: unknown): string {
  if (Number.isNaN(Date.parse(text(value)))) throw new WrongShape();
  return text(value);
}
function list<T>(value: unknown, read: (value: unknown) => T): T[] {
  if (!Array.isArray(value)) throw new WrongShape();
  return value.map(read);
}
const oneOf =
  <T extends string>(known: readonly T[]) =>
  (value: unknown): T => {
    const found = known.find((item) => item === value);
    if (!found) throw new WrongShape();
    return found;
  };
function matching(pattern: RegExp, value: unknown): string {
  if (!pattern.test(text(value))) throw new WrongShape();
  return text(value);
}

function readEvent(value: unknown): IncidentEvent {
  const raw = object(value);
  return {
    at: time(raw.at),
    kind: oneOf(EVENTS)(raw.kind),
    cause: optional(raw.cause, (cause) => {
      const { name, confidence } = object(cause);
      return { name: words(name), confidence: words(confidence) };
    }),
    summary: words(raw.summary),
    nextStep: optional(raw.next_step, words),
    evidence: list(raw.evidence ?? [], words),
  };
}

function readFacts(raw: Json): WatchFacts {
  return {
    host: words(raw.host),
    state: oneOf(STATES)(raw.state),
    checkedAt: optional(raw.checked_at, time),
    endsAt: time(raw.ends_at),
    endedBecause: optional(raw.ended_because, oneOf(ENDINGS)),
    pausedAt: optional(raw.paused_at, time),
    incidents: list(raw.incidents, (value) => {
      const incident = object(value);
      return {
        openedAt: time(incident.opened_at),
        closedAt: optional(incident.closed_at, time),
        events: list(incident.events, readEvent),
      };
    }),
  };
}

export function readWatch(value: unknown): Watch {
  const raw = object(object(value).watch);
  const address = words(raw.address);
  return {
    ...readFacts(raw),
    publicId: matching(PUBLIC_ID, raw.public_id),
    address,
    nextCheckAbout: optional(raw.next_check_about, time),
    dataDeletedAt: time(raw.data_deleted_at),
    lastResult: optional(raw.last_result, (last) => cleaned(readResult(last), address)),
    channels: list(raw.channels, (item) => {
      const channel = object(item);
      return {
        id: matching(/^[\w-]{1,64}$/, channel.id),
        kind: oneOf(KINDS)(channel.kind),
        state: oneOf(CHANNEL_STATES)(channel.state),
        lastDeliveryAt: optional(channel.last_delivery_at, time),
        lastFailureAt: optional(channel.last_failure_at, time),
      };
    }),
  };
}

/** The engine hides a part of very long names in a result. The address of the watch is whole. */
function cleaned(result: CheckResult, address: string): CheckResult {
  const straight = result.finalAddress === result.address;
  return {
    ...result,
    summary: visible(result.summary),
    cause: result.cause && {
      name: visible(result.cause.name),
      confidence: visible(result.cause.confidence),
      basis: visible(result.cause.basis),
    },
    nextStep: result.nextStep && visible(result.nextStep),
    note: result.note && visible(result.note),
    evidence: result.evidence.map(visible),
    address,
    finalAddress: straight ? address : result.finalAddress && visible(result.finalAddress),
    checkedAt: visible(result.checkedAt),
  };
}

export function readStatus(value: unknown): Status {
  const raw = object(value);
  return {
    ...readFacts(raw),
    results: list(raw.results, (item) => {
      const check = object(item);
      return { at: time(check.at), verdict: oneOf(LOOKS)(check.verdict), ...readSteps(check) };
    }),
    days: list(raw.days, (item) => {
      const day = object(item);
      return {
        day: matching(/^\d{4}-\d\d-\d\d$/, time(day.day)),
        working: count(day.working),
        broken: count(day.broken),
        could_not_check: count(day.could_not_check),
      };
    }),
    lastRoundAt: optional(raw.last_round_at, time),
  };
}

// --- Asking ---------------------------------------------------------------------------------

const readToken = (value: unknown) => matching(TOKEN, object(value).token);

function withToken<T>(
  token: string,
  path: string,
  init: RequestInit,
  read: (body: unknown) => T,
): Promise<Answer<T>> {
  const headers = { ...init.headers, "X-Helix-Token": token };
  return ask(`/api/watch${path}`, { ...init, headers }, SHORT_TIMEOUT_MS, read);
}

/** Checks the address first, so this can take as long as a check. The token comes only here. */
export const startWatch = (address: string) =>
  ask("/api/watches", post({ address }), CHECK_TIMEOUT_MS, (body) => ({
    token: readToken(body),
    watch: readWatch(body),
  }));

export const openWatch = (token: string) => withToken(token, "", {}, readWatch);
export const renewWatch = (token: string) => withToken(token, "/renew", post({}), readWatch);
export const pauseWatch = (token: string) => withToken(token, "/pause", post({}), readWatch);
export const resumeWatch = (token: string) => withToken(token, "/resume", post({}), readWatch);
export const replaceToken = (token: string) => withToken(token, "/token", post({}), readToken);
export const deleteWatch = (token: string) =>
  withToken(token, "", { method: "DELETE" }, (body) => {
    if (object(body).deleted !== true) throw new WrongShape();
    return true;
  });

/** The webhook is sent this once. Nothing that comes back holds it. */
export const addChannel = (token: string, kind: ChannelKind, webhook: string) =>
  withToken(
    token,
    "/channels",
    post(kind === "ntfy" ? { kind } : { kind, webhook }),
    (body): AddedChannel => {
      const raw = object(body);
      const channel = object(raw.channel);
      return {
        channel: {
          id: matching(/^[\w-]{1,64}$/, channel.id),
          kind: oneOf(KINDS)(channel.kind),
        },
        topic: optional(raw.topic, (topic) => matching(/^[\w-]{1,64}$/, topic)),
      };
    },
  );
export const confirmChannel = (token: string, id: string, code: string) =>
  withToken(token, `/channels/${id}/confirm`, post({ code }), readWatch);
export const sendNewCode = (token: string, id: string) =>
  withToken(token, `/channels/${id}/code`, post({}), () => true);
export const removeChannel = (token: string, id: string) =>
  withToken(token, `/channels/${id}`, { method: "DELETE" }, readWatch);

export function openStatus(id: string): Promise<Answer<Status>> {
  if (!PUBLIC_ID.test(id)) return Promise.resolve({ ok: false, problem: problem("not_found") });
  return ask(`/api/status/${id}`, {}, SHORT_TIMEOUT_MS, readStatus);
}
