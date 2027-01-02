/**
 * Answers of the API about watches, in the shapes and with the values of its notes, which were
 * recorded from the tests of the server. What the notes leave out ("…") comes from a recorded check.
 * Links are put together from parts, so that no file holds anything that looks like a key.
 */
import { raw } from "./results";

export const TOKEN = "5ba5".repeat(16);
export const NEW_TOKEN = "7084".repeat(16);
export const PUBLIC_ID = "fd21".repeat(8);
export const TOPIC = `helix-${"da90".repeat(8)}`;
/** Only its beginning is that of a real one. */
export const WEBHOOK = ["https://discord.com/api", "webhooks", "1", "not-a-real-one"].join("/");

const START = "2027-01-02T19:00:40+00:00";
const LATER = "2027-01-02T19:30:40+00:00";
const END = "2027-01-02T20:00:40+00:00";

const DATABASE = {
  summary: "The app reports that it cannot use its database",
  next_step: "Check that the database is running, within its quota, and that its address is current.",
  evidence: ['the health response says "checks.database": "down"', "status 503"],
};
const cause = { name: "database_down", confidence: "high" };

const address = "http://shop.example/cart";
const workingCheck = {
  ...raw.working, address, final_address: address, evidence: ["status 200"], checked_at: START,
};
const brokenCheck = {
  ...workingCheck, ...DATABASE, verdict: "broken", status: 503, tries: 2, failed_tries: 2,
  cause: { ...cause, basis: "the app's own health check says so" },
  note: "failed twice, 3 seconds apart", checked_at: LATER,
};

export const opened = { at: LATER, kind: "opened", cause, ...DATABASE };
const recovered = {
  at: END, kind: "recovered", cause: null, summary: "The site answered with status 200", next_step: null, evidence: [],
};
export const openIncident = { opened_at: LATER, closed_at: null, events: [opened] };
export const closedIncident = { opened_at: LATER, closed_at: END, events: [opened, recovered] };

export const waiting = {
  id: "3078121ccf21ef4d", kind: "discord", state: "waiting", last_delivery_at: null, last_failure_at: null,
};
export const active = {
  id: "85ee45d9451237c6", kind: "ntfy", state: "active", last_delivery_at: LATER, last_failure_at: null,
};

export const working = {
  public_id: PUBLIC_ID, address, host: "shop.example", state: "working",
  checked_at: START, started_at: START, ends_at: "2027-04-02T19:00:40+00:00", ended_because: null, paused_at: null,
  next_check_about: LATER, data_deleted_at: "2027-05-02T19:00:40+00:00",
  last_result: workingCheck, incidents: [] as object[], channels: [] as object[],
};
export const broken = {
  ...working, state: "broken", checked_at: LATER, next_check_about: END,
  last_result: brokenCheck, incidents: [openIncident], channels: [waiting, active],
};
export const paused = { ...working, state: "paused", paused_at: LATER, next_check_about: null, channels: [active] };
export const ended = { ...working, state: "ended", ended_because: "time", next_check_about: null, channels: [active] };

const withoutProof = ({ at, kind, cause: why, summary }: typeof opened | typeof recovered) => ({
  at, kind, cause: why, summary,
});
const timings_ms = { lookup: 0.1, connect: 0.2, tls: 0.0, wait: 0.3, read: 0.0, total: 0.6 };
export const status = {
  host: "shop.example", state: "working", checked_at: END, started_at: START, ends_at: working.ends_at,
  ended_because: null as string | null, paused_at: null as string | null,
  results: [
    { at: END, verdict: "working", stopped_at: null, timings_ms: timings_ms as object | null },
    { at: LATER, verdict: "broken", stopped_at: null, timings_ms: timings_ms as object | null },
  ],
  days: [{ day: "2027-01-02", working: 2, broken: 1, could_not_check: 0 }],
  incidents: [{ ...closedIncident, events: [withoutProof(opened), withoutProof(recovered)] }] as object[],
  last_round_at: END as string | null,
};
export const openStatus = {
  ...status, state: "broken", checked_at: LATER, results: status.results.slice(1),
  incidents: [{ ...openIncident, events: [withoutProof(opened)] }],
};

export const limits = { on: true, most: 25, per_site: 3, visitor_per_day: 3, channels_per_watch: 3 };
