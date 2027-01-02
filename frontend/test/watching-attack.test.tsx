/** What goes wrong when answers come late or out of order. Each was a defect once. */
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { aboutState } from "@/lib/watch-words";
import { readStatus, readWatch } from "@/lib/watching";
import Manage from "@/pages/manage";

import about from "./about.json";
import * as api from "./watches";

const { TOKEN, NEW_TOKEN } = api;
type Answer = { status?: number; body: object };
/** Each call waits until the test answers it. */
let open: { call: string; token: string; answer: (reply: Answer) => Promise<void> }[] = [];

const waiting = (call: string) => waitFor(() => {
  const found = open.find((each) => each.call === call);
  if (!found) throw new Error(`no ${call}`);
  open.splice(open.indexOf(found), 1);
  return found;
});
const press = (name: string) => userEvent.click(screen.getByRole("button", { name }));
const watch = (body: object): Answer => ({ body: { watch: body } });

beforeEach(async () => {
  open = [];
  vi.stubGlobal("fetch", (url: string, init: RequestInit = {}) => {
    if (url === "/api/about") return Promise.resolve(Response.json({ ...about, watching: api.limits }));
    return new Promise<Response>((done) => {
      open.push({
        call: `${init.method ?? "GET"} ${url}`,
        token: (init.headers as Record<string, string>)["X-Helix-Token"],
        answer: ({ status = 200, body }) => act(async () => done(Response.json(body, { status }))),
      });
    });
  });
  history.replaceState(null, "", `/manage#${TOKEN}`);
  render(<Manage />);
});
afterEach(() => {
  vi.unstubAllGlobals();
  history.replaceState(null, "", "/");
});

it("never shows the dead link as the new one when an older answer comes late", async () => {
  await (await waiting("GET /api/watch")).answer(watch(api.broken));
  await press("Type the code");
  await userEvent.type(screen.getByLabelText("Code"), "867998");
  await press("Confirm");
  const late = await waiting(`POST /api/watch/channels/${api.waiting.id}/confirm`);
  await press("Replace the private link");
  await (await waiting("POST /api/watch/token")).answer({ body: { token: NEW_TOKEN } });
  await late.answer(watch({ ...api.broken, channels: [{ ...api.waiting, state: "active" }] }));
  expect(screen.getByText(`${location.origin}/manage#${NEW_TOKEN}`)).toBeVisible();
  expect(document.body.textContent).not.toContain(TOKEN);
  await press("Pause the checks");
  expect((await waiting("POST /api/watch/pause")).token).toBe(NEW_TOKEN);
});

it("does not open a deleted watch again when an older answer comes late", async () => {
  await (await waiting("GET /api/watch")).answer(watch(api.broken));
  await press("Type the code");
  await userEvent.type(screen.getByLabelText("Code"), "867998");
  await press("Confirm");
  const late = await waiting(`POST /api/watch/channels/${api.waiting.id}/confirm`);
  await press("Delete everything now");
  await press("Yes, delete it");
  await (await waiting("DELETE /api/watch")).answer({ body: { deleted: true } });
  await late.answer(watch(api.broken));
  expect(screen.getByRole("heading", { level: 1, name: "Deleted" })).toBeVisible();
});

it("looks again when somebody comes back to the tab, and lets nothing old undo a button", async () => {
  await (await waiting("GET /api/watch")).answer(watch(api.working));
  const state = () => document.querySelector(".lead")?.textContent;
  act(() => void document.dispatchEvent(new Event("visibilitychange")));
  await (await waiting("GET /api/watch")).answer(watch(api.broken));
  expect(state()).toBe("Broken");

  act(() => void document.dispatchEvent(new Event("visibilitychange")));
  const late = await waiting("GET /api/watch");
  await press("Pause the checks");
  await (await waiting("POST /api/watch/pause")).answer(watch(api.paused));
  await late.answer(watch(api.broken));
  expect(state()).toBe("Paused");
});

it("does not give an earlier cause as the one of now", () => {
  const other = { ...api.opened, at: "2027-01-02T20:00:40+00:00", kind: "new_cause", summary: "Another cause" };
  const checked_at = "2027-01-02T20:30:40+00:00";
  const incidents = [{ ...api.openIncident, events: [api.opened, other] }];
  // The private page knows what the last check found.
  expect(aboutState(readWatch({ watch: { ...api.broken, checked_at, incidents } }))).toBe(
    "The app reports that it cannot use its database.",
  );
  const status = { ...api.openStatus, incidents };
  expect(aboutState(readStatus({ ...status, checked_at }))).toBe(
    "The last check failed. Helix has named 2 causes in this incident. The newest: Another cause.",
  );
  expect(aboutState(readStatus({ ...status, checked_at: other.at }))).toBe("Another cause.");
});

it("explains a watch that had to make room, and keeps its history public", () => {
  const ended = { ...api.status, state: "ended", ended_because: "place" };
  expect(aboutState(readStatus(ended))).toMatch(/no confirmed channel.*all places were taken/);
});
