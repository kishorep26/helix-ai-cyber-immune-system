import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { CheckSite } from "@/components/CheckSite";
import { explain } from "@/lib/explain";
import { aboutDays, aboutState, endsSoon, lastDays, watchRefusal } from "@/lib/watch-words";
import { readStatus, readWatch, tokenIn } from "@/lib/watching";
import AboutTheChecks from "@/pages/about-checks";
import Manage from "@/pages/manage";
import OneIncident from "@/pages/status/[id]/[incident]";
import PublicStatus from "@/pages/status/[id]/index";
import WatchASite from "@/pages/watch";

import about from "./about.json";
import { raw } from "./results";
import * as api from "./watches";

const { TOKEN, NEW_TOKEN, PUBLIC_ID, TOPIC, WEBHOOK } = api;
type Reply = { status?: number; body: unknown } | "offline" | "never";
interface Sent {
  call: string;
  url: string;
  headers: Record<string, string>;
  body: string;
}
let sent: Sent[] = [];

/** Stands in for the API. Several replies to one call are given one after the other. */
function serve(replies: Record<string, Reply | Reply[]>, watching: object | undefined = api.limits) {
  sent = [];
  vi.stubGlobal("fetch", (url: string, init: RequestInit = {}) => {
    const call = `${init.method ?? "GET"} ${url}`;
    if (url === "/api/about") return Promise.resolve(Response.json({ ...about, watching }));
    sent.push({ call, url, headers: { ...(init.headers as object) }, body: String(init.body ?? "") });
    const found = replies[call];
    const reply = Array.isArray(found) ? (found.length > 1 ? found.shift() : found[0]) : found;
    if (!reply) throw new Error(`Nobody expected ${call}`);
    if (reply === "offline") return Promise.reject(new TypeError("failed"));
    if (reply === "never") return new Promise(() => {});
    return Promise.resolve(Response.json(reply.body, { status: reply.status ?? 200 }));
  });
}
const watch = (body: object): Reply => ({ body: { watch: body } });
const fail = (code: string, status = 409, message = "The API says why."): Reply => ({
  status,
  body: { error: { code, message, retry_at: null, retry_after_seconds: null } },
});
const press = (name: string | RegExp) => userEvent.click(screen.getByRole("button", { name }));
const title = (name: string | RegExp) => screen.findByRole("heading", { level: 1, name });
const region = (name: string) =>
  within(screen.getByRole("heading", { level: 2, name }).closest("section") as HTMLElement);
const go = (path: string) => history.replaceState(null, "", path);

let written: string[] = [];
beforeEach(() => {
  written = [];
  vi.spyOn(Storage.prototype, "setItem").mockImplementation((key, value) => void written.push(key + value));
  for (const method of ["log", "info", "warn", "error"] as const) {
    vi.spyOn(console, method).mockImplementation((...parts) => void written.push(parts.join(" ")));
  }
});
afterEach(() => {
  expect(written).toEqual([]);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  go("/");
});

describe("offering to watch", () => {
  const check = async (body: object, watching?: object) => {
    serve({ "POST /api/check": { body: { result: body, reused: false } } }, watching);
    render(<CheckSite>below</CheckSite>);
    await userEvent.type(screen.getByLabelText("Address of the site"), "https://name.example/a+b?c=d&e");
    await press("Check this site");
    await screen.findByRole("heading", { level: 3, name: "Why" });
  };

  it("is a link that only fills in the address", async () => {
    await check(raw.working, api.limits);
    const link = await screen.findByRole("link", { name: "Watch this site" });
    const href = link.getAttribute("href") as string;
    expect(href.startsWith("/watch#site=")).toBe(true);
    expect(new URLSearchParams(href.split("#")[1]).get("site")).toBe("https://name.example/a+b?c=d&e");
  });

  it.each([[{ ...api.limits, on: false }], [undefined]])("is not there while it is off: %j", async (off) => {
    vi.unstubAllGlobals();
    await check(raw.broken, off ?? { on: false });
    expect(document.body.textContent).not.toMatch(/watch this site|private link|ntfy/i);
    expect(screen.getByRole("link", { name: "Set it up on GitHub" })).toBeVisible();
  });

  it("is not there for an address that is not allowed", async () => {
    serve({ "POST /api/check": fail("address_not_allowed", 422) });
    render(<CheckSite>below</CheckSite>);
    await userEvent.type(screen.getByLabelText("Address of the site"), "http://127.0.0.1/");
    await press("Check this site");
    await screen.findByText("Not allowed");
    expect(screen.queryByText("Watch this site")).not.toBeInTheDocument();
  });
});

describe("starting a watch", () => {
  const started: Reply = { status: 201, body: { token: TOKEN, watch: api.working } };
  const added = (kind: string, topic: string | null): Reply => ({
    status: 201,
    body: { channel: { ...api.waiting, kind }, topic, code_valid_seconds: 900 },
  });
  const open = async (replies: Parameters<typeof serve>[0], hash = "#site=http%3A%2F%2Fshop.example%2Fcart") => {
    serve(replies);
    go(`/watch${hash}`);
    render(<WatchASite />);
    return screen.findByLabelText("Address to watch");
  };

  it("says what it means first, and starts nothing by itself", async () => {
    expect(await open({})).toHaveValue("http://shop.example/cart");
    expect(screen.getByText(/nobody can recover it if you lose it/)).toBeVisible();
    expect(screen.getByText(/about every half hour, from one place: Virginia, USA/)).toBeVisible();
    expect(screen.getByText(/ends after 90 days/)).toBeVisible();
    expect(screen.getByText(/encrypted form/)).toBeVisible();
    expect(sent).toEqual([]);
  });

  it("goes from the address to a confirmed ntfy channel", async () => {
    await open({
      "POST /api/watches": started,
      "POST /api/watch/channels": added("ntfy", TOPIC),
      [`POST /api/watch/channels/${api.waiting.id}/confirm`]: watch({ ...api.working, channels: [api.active] }),
    });
    await press("Start watching");
    expect(sent[0].headers["X-Helix-Client"]).toBe("web");
    expect(JSON.parse(sent[0].body)).toEqual({ address: "http://shop.example/cart" });

    expect(await screen.findByRole("heading", { name: "2. Save your link" })).toHaveFocus();
    expect(screen.getByText(`${location.origin}/manage#${TOKEN}`)).toBeVisible();
    expect(screen.getByText(`${location.origin}/status/${PUBLIC_ID}`)).toBeVisible();
    expect(screen.getByText(/nobody can recover it/)).toBeVisible();
    // A reload keeps the link: after the #, where no server sees it.
    expect(location.pathname + location.search).toBe("/watch");
    expect(location.hash).toBe(`#token=${TOKEN}`);

    await press("I have saved it, go on");
    expect(screen.queryByText(new RegExp(TOKEN))).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "3. Where to tell you" })).toHaveFocus();
    await press("Send a test code");
    expect(JSON.parse(sent[1].body)).toEqual({ kind: "ntfy" });
    expect(await screen.findByText(TOPIC)).toBeVisible();

    await userEvent.type(screen.getByLabelText("Code"), "867 998");
    await press("Confirm");
    expect(JSON.parse(sent[2].body)).toEqual({ code: "867 998" });
    expect(await screen.findByRole("heading", { name: "All set" })).toHaveFocus();
    expect(screen.getByRole("link", { name: "Open your private page" })).toHaveAttribute("href", `/manage#${TOKEN}`);
  });

  it("copies and downloads the private link", async () => {
    await open({ "POST /api/watches": started });
    await press("Start watching");
    const copied = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", Object.assign(Object.create(navigator), { clipboard: { writeText: copied } }));
    await press("Copy the link");
    expect(copied).toHaveBeenCalledWith(`${location.origin}/manage#${TOKEN}`);
    expect(screen.getByText(/^Copied\./)).toBeVisible();

    let file: Blob | null = null;
    vi.stubGlobal("URL", Object.assign(URL, {
      createObjectURL: (blob: Blob) => ((file = blob), "blob:x"),
      revokeObjectURL: () => {},
    }));
    const clicked = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    await press("Download it");
    expect(clicked).toHaveBeenCalledOnce();
    expect(await (file as unknown as Blob).text()).toContain(`/manage#${TOKEN}`);
  });

  it("selects the link when the browser does not allow copying", async () => {
    await open({ "POST /api/watches": started });
    await press("Start watching");
    await press("Copy the link");
    expect(await screen.findByText(/did not allow copying/)).toBeVisible();
    expect(getSelection()?.toString()).toContain(TOKEN);
  });

  it("sends a webhook once and never shows it again", async () => {
    await open({ "POST /api/watches": started, "POST /api/watch/channels": [fail("webhook_not_valid", 422), added("discord", null)] });
    await press("Start watching");
    await press("I have saved it, go on");
    await userEvent.click(screen.getByLabelText(/^Discord/));
    await press("Send a test code");
    expect(screen.getByRole("alert")).toHaveTextContent(/Paste the address of a Discord webhook/);
    expect(sent).toHaveLength(1);
    await userEvent.type(screen.getByLabelText(/Discord webhook/), WEBHOOK);
    await press("Send a test code");
    expect(await screen.findByRole("alert")).toHaveTextContent(/not a webhook address/);
    await press("Send a test code");
    await screen.findByLabelText("Code");
    expect(JSON.parse(sent[2].body)).toEqual({ kind: "discord", webhook: WEBHOOK });
    expect(document.body.innerHTML).not.toContain("not-a-real-one");
    expect(sent.every(({ url }) => !url.includes("discord"))).toBe(true);
  });

  it("gives the whole page to “all places are taken”", async () => {
    await open({ "POST /api/watches": fail("watches_full") });
    await press("Start watching");
    await title("All places are taken");
    expect(screen.getByRole("link", { name: "Run it yourself" })).toBeVisible();
  });

  it.each(["address_has_secret", "address_not_allowed", "bad_request"])("goes back to the box after %s", async (code) => {
    const box = await open({ "POST /api/watches": fail(code, 422) });
    await press("Start watching");
    expect(await screen.findByRole("alert")).toHaveTextContent("The API says why.");
    expect(box).toHaveFocus();
    expect(box).toBeInvalid();
  });

  it("is honest about an answer that got lost", async () => {
    await open({ "POST /api/watches": "offline" });
    await press("Start watching");
    expect(await screen.findByText(/a watch was started that nobody can open/)).toBeVisible();
  });

  it("does not start twice", async () => {
    await open({ "POST /api/watches": "never" });
    await press("Start watching");
    await press("Checking the address");
    expect(sent).toHaveLength(1);
    expect(screen.getByText(/can take 25 seconds, or 120 on onrender\.com/)).toBeVisible();
  });

  it("says so when watching is off", async () => {
    serve({}, { on: false });
    render(<WatchASite />);
    await title("Helix does not watch sites at the moment");
    expect(screen.queryByLabelText("Address to watch")).not.toBeInTheDocument();
  });
});

describe("the private page", () => {
  const open = async (replies: Parameters<typeof serve>[0], token = TOKEN) => {
    serve(replies);
    go(`/manage#${token}`);
    await act(async () => void render(<Manage />));
  };
  const reading = (body: object) => ({ "GET /api/watch": watch(body) });

  it("shows a working watch without alerts", async () => {
    await open(reading(api.working));
    await title("shop.example");
    expect(screen.getByText("http://shop.example/cart")).toBeVisible();
    expect(screen.getByText(/^About 2 January 2027, 19:30 UTC/)).toBeVisible();
    expect(screen.getByText("2 April 2027, 19:00 UTC, unless you renew it")).toBeVisible();
    expect(screen.getByText("You will not hear about the next failure")).toBeVisible();
    expect(region("Incidents").getByText("None so far.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Pause the checks" })).toBeVisible();
  });

  it("shows the note of a site that works but was slow to start", async () => {
    const note = "the site was slow to start: it answered after 45 seconds";
    const timings_ms = { lookup: 9, connect: 20, tls: 0, wait: 45_000, read: 1, total: 45_030 };
    await open(reading({ ...api.working, last_result: { ...api.working.last_result, note, timings_ms } }));
    await title("shop.example");
    expect(screen.getByText("The site was slow to start: it answered after 45 seconds.")).toBeVisible();
    expect(screen.getByText("It works, but it took 45.0 seconds to answer.")).toBeVisible();
  });

  it("shows a broken one with its evidence and its channels", async () => {
    await open(reading(api.broken));
    await title("shop.example");
    const incidents = region("Incidents");
    expect(incidents.getByText('the health response says "checks.database": "down"')).toBeVisible();
    expect(incidents.getByText(/What to do next: Check that the database is running/)).toBeVisible();
    expect(incidents.getByText(/Confidence: high\./)).toBeVisible();
    const alerts = region("Alerts");
    expect(alerts.getByText("Waiting for its code")).toBeVisible();
    expect(alerts.getByText("Confirmed")).toBeVisible();
    expect(alerts.getByText("Last message: 2 January 2027, 19:30 UTC.")).toBeVisible();
    expect(alerts.queryByText("You will not hear about the next failure")).not.toBeInTheDocument();
  });

  it.each([
    ["no_data", "No data", /cannot say whether the site works.*broken when Helix could last tell/],
    ["could_not_check", "Could not check", /How that went on is not known/],
  ])("does not repeat the last verdict in %s", async (state, word, text) => {
    await open(reading({ ...api.broken, state }));
    const page = (await title("shop.example")).parentElement as HTMLElement;
    expect(page.querySelector(".lead")?.textContent).toBe(word);
    expect(screen.getByText(text)).toBeVisible();
    expect(region("Incidents").getByText("Helix does not know how it went on.")).toBeVisible();
  });

  it("says when a channel was switched off, and when an alert was lost", async () => {
    const off = { ...api.waiting, state: "off" };
    const lost = { ...api.active, last_failure_at: "2027-01-02T20:00:40+00:00" };
    await open(reading({ ...api.working, channels: [off, lost] }));
    await title("shop.example");
    expect(screen.getByText("Switched off")).toBeVisible();
    expect(screen.getByText(/Discord said that this channel is gone.*remove it, and add a new one/)).toBeVisible();
    expect(screen.getByText(/newest alert did not get through, on 2 January 2027, 20:00 UTC/)).toBeVisible();
    cleanChannels();
  });
  const cleanChannels = () => expect(screen.getAllByRole("button", { name: /^Remove / })).toHaveLength(2);

  it("has room for only as many channels as the API says", async () => {
    const three = ["a", "b", "c"].map((id) => ({ ...api.active, id }));
    await open(reading({ ...api.working, channels: three }));
    await title("shop.example");
    expect(await screen.findByText(/no room for another channel/)).toBeVisible();
    expect(screen.getByText("ntfy 3", { selector: "dt" })).toBeVisible();
    expect(screen.queryByRole("button", { name: /Add/ })).not.toBeInTheDocument();
  });

  it("pauses, says what that means, and goes on", async () => {
    await open({
      ...reading(api.working),
      "POST /api/watch/pause": watch(api.paused),
      "POST /api/watch/resume": watch({ ...api.working, state: "no_data" }),
    });
    await title("shop.example");
    await press("Pause the checks");
    expect(await screen.findByText(/^The checks were paused on 2 January 2027, 19:30 UTC/)).toBeVisible();
    expect(screen.getByText(/still ends on the same day.*does not send the reminder/)).toBeVisible();
    expect(screen.getByText("None while the checks are paused")).toBeVisible();
    expect(region("The last check").getByText(/How the site is doing now is not known/)).toBeVisible();
    await press("Go on with the checks");
    expect(await screen.findByText("No data")).toBeVisible();
  });

  it("warns in the last week, and renews", async () => {
    const soon = new Date(Date.now() + 3 * 86_400_000).toISOString();
    await open({ ...reading({ ...api.working, ends_at: soon }), "POST /api/watch/renew": watch({ ...api.working, ends_at: "2099-01-01T00:00:00+00:00" }) });
    await title("shop.example");
    expect(screen.getByText(/^This watch ends on/)).toBeVisible();
    await press("Renew for 90 days");
    expect(await screen.findByText("Renewed. The watch now ends on 1 January 2099.")).toBeVisible();
    expect(screen.queryByText(/^This watch ends on/)).not.toBeInTheDocument();
  });

  it.each([
    ["time", /ends after 90 days unless it is renewed/, /if there is a free place/],
    ["opted_out", /owner of the site asked it to stay away/, /only after the owner of the site has allowed Helix again/],
    ["robots", /robots\.txt file has a rule/, /ends again at the next round/],
  ])("explains a watch that ended by %s", async (ended_because, why, how) => {
    await open(reading({ ...api.ended, ended_because }));
    await title("shop.example");
    expect(screen.getByText(why)).toBeVisible();
    expect(screen.getByText(how)).toBeVisible();
    expect(screen.getByRole("button", { name: "Bring it back for 90 days" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Pause the checks" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Add/ })).not.toBeInTheDocument();
  });

  it("replaces the link, and uses the new one from then on", async () => {
    await open({ ...reading(api.working), "POST /api/watch/token": { body: { token: NEW_TOKEN } }, "POST /api/watch/pause": watch(api.paused) });
    await title("shop.example");
    await press("Replace the private link");
    expect(await screen.findByText(`${location.origin}/manage#${NEW_TOKEN}`)).toBeVisible();
    expect(location.hash).toBe(`#${NEW_TOKEN}`);
    await press("Pause the checks");
    expect(sent.at(-1)?.headers["X-Helix-Token"]).toBe(NEW_TOKEN);
  });

  it("deletes only after a second yes", async () => {
    await open({ ...reading(api.working), "DELETE /api/watch": { body: { deleted: true } } });
    await title("shop.example");
    await press("Delete everything now");
    expect(screen.getByText("Delete the watch on shop.example and all its history?").parentElement).toHaveFocus();
    await press("Keep it");
    expect(screen.getByRole("button", { name: "Delete everything now" })).toHaveFocus();
    expect(sent).toHaveLength(1);
    await press("Delete everything now");
    await press("Yes, delete it");
    await title("Deleted");
    expect(location.href).not.toContain(TOKEN);
  });

  it("adds a channel, sends a new code and confirms it", async () => {
    const path = `/api/watch/channels/${api.waiting.id}`;
    await open({
      "GET /api/watch": [watch(api.working), watch({ ...api.working, channels: [{ ...api.waiting, kind: "slack" }] })],
      "POST /api/watch/channels": { status: 201, body: { channel: { ...api.waiting, kind: "slack" }, topic: null, code_valid_seconds: 900 } },
      [`POST ${path}/confirm`]: [
        fail("code_wrong", 422, "This is not the code that Helix sent. You have 4 more tries."),
        fail("code_expired", 410),
        watch({ ...api.working, channels: [{ ...api.waiting, kind: "slack", state: "active" }] }),
      ],
      [`POST ${path}/code`]: { body: { code_valid_seconds: 900 } },
    });
    await title("shop.example");
    await press("Add a channel");
    await userEvent.click(screen.getByLabelText(/^Slack/));
    await userEvent.type(screen.getByLabelText(/Slack webhook/), "x");
    await press("Send a test code");
    await userEvent.type(await screen.findByLabelText("Code"), "111111");
    await press("Confirm");
    expect(await screen.findByText(/You have 4 more tries/)).toBeVisible();
    expect(screen.getByLabelText("Code")).toHaveFocus();
    await press("Confirm");
    expect(await screen.findByText(/good for 15 minutes and 5 tries/)).toBeVisible();
    await press("Send a new code");
    expect(await screen.findByText(/A new code is on its way/)).toBeVisible();
    await press("Confirm");
    expect(await screen.findByText("Confirmed. Alerts go to Slack from now on.")).toBeVisible();
  });

  it("takes up a channel that still waits, and removes one after asking", async () => {
    await open({ ...reading(api.broken), [`DELETE /api/watch/channels/${api.active.id}`]: watch({ ...api.broken, channels: [api.waiting] }) });
    await title("shop.example");
    await press("Type the code");
    expect(screen.getByRole("heading", { name: "The code for Discord" })).toBeVisible();
    await press("Remove ntfy");
    await press("Yes, remove it");
    await waitFor(() => expect(screen.queryByRole("button", { name: "Remove ntfy" })).not.toBeInTheDocument());
  });

  it.each(["", "5ba5", "main", `${TOKEN}0`, TOKEN.toUpperCase()])("does not ask the API about the broken link “%s”", async (token) => {
    await open({}, token);
    await title("This link does not open a watch");
    expect(sent).toEqual([]);
    expect(screen.getByText(/cannot be recovered/)).toBeVisible();
  });

  it("says when a link was replaced, also in the middle of things", async () => {
    await open({ ...reading(api.working), "POST /api/watch/pause": fail("link_not_valid", 404) });
    await title("shop.example");
    await press("Pause the checks");
    await title("This link does not open a watch");
  });

  it("opens another link that is pasted into the same tab", async () => {
    await open(reading(api.working));
    await title("shop.example");
    go(`/manage#${NEW_TOKEN}`);
    act(() => void dispatchEvent(new HashChangeEvent("hashchange")));
    await waitFor(() => expect(sent.at(-1)?.headers["X-Helix-Token"]).toBe(NEW_TOKEN));
    await title("shop.example");
  });

  it("keeps the link when somebody skips to the content", async () => {
    await open(reading(api.working));
    await title("shop.example");
    await userEvent.click(screen.getByRole("link", { name: "Skip to the content" }));
    expect(location.hash).toBe(`#${TOKEN}`);
    expect(screen.getByRole("main")).toHaveFocus();
  });

  it.each([
    ["watching_off", "Helix does not watch sites at the moment"],
    ["unavailable", "Helix itself is not working"],
  ])("lets you try again after %s", async (code, name) => {
    await open({ "GET /api/watch": [fail(code, 503), watch(api.working)] });
    await title(name);
    await press("Try again");
    await title("shop.example");
  });

  it("looks again when the watch has ended in the meantime", async () => {
    await open({ "GET /api/watch": [watch(api.working), watch(api.ended)], "POST /api/watch/pause": fail("watch_ended") });
    await title("shop.example");
    await press("Pause the checks");
    expect(await screen.findByText(/Renew the watch first/)).toBeVisible();
    expect(await screen.findByText("None, the watch has ended")).toBeVisible();
  });
});

describe("the token", () => {
  it("is only ever in the header and after the #", async () => {
    const path = `/api/watch/channels/${api.active.id}`;
    serve({
      "GET /api/watch": watch({ ...api.broken, channels: [api.active] }),
      "POST /api/watch/pause": fail("unavailable", 503),
      "POST /api/watch/renew": "offline",
      [`DELETE ${path}`]: watch(api.broken),
    });
    go(`/manage#${TOKEN}`);
    render(<Manage />);
    await title("shop.example");
    await press("Pause the checks");
    await screen.findByText(/Helix itself is not working/);
    await press("Renew for 90 days");
    await waitFor(() => expect(sent).toHaveLength(3));
    await press("Remove ntfy");
    await press("Yes, remove it");
    await waitFor(() => expect(sent).toHaveLength(4));
    for (const { url, headers, body } of sent) {
      expect(url + body).not.toContain(TOKEN);
      expect(headers["X-Helix-Token"]).toBe(TOKEN);
    }
    expect(document.documentElement.outerHTML).not.toContain(TOKEN);
    expect(location.pathname + location.search + document.title + document.cookie).not.toContain(TOKEN);
    // `written` holds everything put into storage or the console. It is checked after every test.
  });

  it("is not sent for the public pages", async () => {
    serve({ [`GET /api/status/${PUBLIC_ID}`]: { body: api.status } });
    go(`/status/${PUBLIC_ID}#${TOKEN}`);
    render(<PublicStatus />);
    await title("shop.example");
    expect(JSON.stringify(sent)).not.toContain(TOKEN);
  });

  it("is told apart from anything else", () => {
    expect(tokenIn(`#${TOKEN}`)).toBe(TOKEN);
    for (const no of ["", "#", "#main", `#${TOKEN}/x`, `#${TOKEN}\n${TOKEN}`]) expect(tokenIn(no)).toBeNull();
  });
});

describe("the public page", () => {
  const open = async (body: object | Reply) => {
    const reply = typeof body === "object" && "body" in body ? (body as Reply) : { body };
    serve({ [`GET /api/status/${PUBLIC_ID}`]: reply });
    go(`/status/${PUBLIC_ID}`);
    return render(<PublicStatus />);
  };

  it("shows the state, the checks with their times, and the incidents", async () => {
    await open(api.status);
    await title("shop.example");
    expect(screen.getByText("No open incident.")).toBeVisible();
    expect(screen.getByRole("link", { name: /Failing for about 30 minutes/ })).toHaveAttribute(
      "href", `/status/${PUBLIC_ID}/1798918240`,
    );
    expect(screen.getByText(/This is the check of 2 January 2027, 20:00 UTC: working/)).toBeVisible();
    await press("2 January 2027, 19:30 UTC");
    expect(screen.getByText(/This is the check of 2 January 2027, 19:30 UTC: broken/)).toBeVisible();
    expect(document.querySelector('meta[name="robots"]') ?? "in the header").toBeTruthy();
  });

  it("draws no times where there are none", async () => {
    await open({ ...api.status, results: [{ ...api.status.results[0], timings_ms: null }] });
    await title("shop.example");
    expect(screen.getByText(/No times were recorded for the check of/)).toBeVisible();
    expect(screen.getByText("No times")).toBeVisible();
  });

  it.each([
    ["no_data", "No data", /no check for an hour/],
    ["no_checks_yet", "No checks yet", /within about 45 minutes/],
    ["could_not_check", "Could not check", /could not tell/],
    ["paused", "Paused", /The checks were paused on 2 January 2027, 19:30 UTC/],
    ["broken", "Broken", /^The app reports that it cannot use its database\.$/],
  ])("has a word for %s", async (state, word, text) => {
    await open({ ...api.openStatus, state, paused_at: state === "paused" ? api.paused.paused_at : null });
    const page = (await title("shop.example")).parentElement as HTMLElement;
    expect(page.querySelector(".state.big")?.textContent).toBe(word);
    expect(screen.getAllByText(text)[0]).toBeVisible();
  });

  it("has nothing to show before the first check", async () => {
    await open({ ...api.status, state: "no_checks_yet", checked_at: null, results: [], days: [], incidents: [], last_round_at: null });
    await title("shop.example");
    expect(screen.getAllByText("None yet")).toHaveLength(2);
    expect(screen.getByText("Helix has seen none.")).toBeVisible();
    expect(screen.getByText(/nothing to show/)).toBeVisible();
    expect(screen.queryByText("Recent checks")).not.toBeInTheDocument();
  });

  it("says nothing about a history that the API holds back", async () => {
    await open({ ...api.status, state: "ended", ended_because: "opted_out", results: [], days: [], incidents: [] });
    await title("shop.example");
    expect(screen.getByText("Ended", { selector: ".state" })).toBeVisible();
    expect(screen.queryByText("Helix has seen none.")).not.toBeInTheDocument();
    expect(screen.queryByText("The last 90 days")).not.toBeInTheDocument();
  });

  it("shows all checks when asked", async () => {
    const results = Array.from({ length: 96 }, (_, index) => ({
      ...api.status.results[0],
      at: new Date(Date.parse(api.status.checked_at) - index * 1_800_000).toISOString(),
    }));
    await open({ ...api.status, results });
    await title("shop.example");
    await press("Show all 96");
    expect(screen.getAllByRole("button", { name: /UTC$/ })).toHaveLength(96);
  });

  it("says when there is no such page", async () => {
    await open(fail("not_found", 404));
    await title("There is no status page here");
    go("/status/nonsense");
    sent = [];
    await act(async () => void render(<PublicStatus />));
    await waitFor(() => expect(screen.getAllByText("There is no status page here")).toHaveLength(2));
    expect(sent).toEqual([]);
  });

  it("does not go on saying “Working” when Helix cannot be reached any more", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    serve({ [`GET /api/status/${PUBLIC_ID}`]: [{ body: api.status }, "offline"] });
    go(`/status/${PUBLIC_ID}`);
    render(<PublicStatus />);
    await title("shop.example");
    await act(() => vi.advanceTimersByTimeAsync(5 * 60_000));
    await title("Helix itself is not working");
    vi.useRealTimers();
  });
});

describe("the page of an incident", () => {
  const open = async (body: object, opened = "1798918240") => {
    serve({ [`GET /api/status/${PUBLIC_ID}`]: { body } });
    go(`/status/${PUBLIC_ID}/${opened}`);
    render(<OneIncident />);
  };

  it("tells it from beginning to end", async () => {
    await open(api.status);
    await title("Failing for about 30 minutes");
    expect(screen.getByText(/^Seen broken on 2 January 2027, 19:30 UTC, and working at 20:00 UTC\. These are the times when Helix looked/)).toBeVisible();
    const steps = screen.getAllByRole("listitem");
    expect(steps).toHaveLength(2);
    expect(steps[0]).toHaveTextContent(/19:30 UTC.*Broken.*cannot use its database.*Confidence: high/);
    expect(steps[1]).toHaveTextContent(/20:00 UTC.*Working again/);
    expect(screen.getByText(/The evidence is not public/)).toBeVisible();
  });

  it("lists a new cause, and says that it is still open", async () => {
    const incident = api.openStatus.incidents[0] as typeof api.openIncident;
    const second = { ...incident.events[0], at: "2027-01-03T00:00:40+00:00", kind: "new_cause", cause: { name: "unknown", confidence: "low" } };
    await open({ ...api.openStatus, checked_at: "2027-01-03T00:30:40+00:00", incidents: [{ ...incident, events: [incident.events[0], second] }] });
    await title("Failing at the last check");
    const steps = screen.getAllByRole("listitem");
    expect(steps[1]).toHaveTextContent(/3 January 2027, 00:00 UTC.*for another reason.*Cause: not known/);
    expect(steps[2]).toHaveTextContent(/00:30 UTC.*incident is still open/);
  });

  it("shows the evidence wherever the API sends it", async () => {
    await open({ ...api.status, incidents: [api.closedIncident] });
    await title("Failing for about 30 minutes");
    expect(screen.getByText('the health response says "checks.database": "down"')).toBeVisible();
    expect(screen.queryByText(/The evidence is not public/)).not.toBeInTheDocument();
  });

  it("does not know how an incident went on after the watch ended", async () => {
    await open({ ...api.openStatus, state: "ended", ended_because: "time" });
    await title("How it went on is not known");
    expect(screen.getByText("Helix does not know how it went on.")).toBeVisible();
  });

  it("says when it is not in the list", async () => {
    await open(api.status, "17");
    await title("This incident is not here");
  });
});

describe("hostile text", () => {
  const evil = `"><img src=x onerror=alert(1)><script>alert(2)</script>\u202Egnp.exe`;
  const shown = evil.replace("\u202E", "\uFFFD");
  const long = "a".repeat(5000);
  const incident = {
    ...api.openIncident,
    events: [{ ...api.opened, cause: { name: evil, confidence: evil }, summary: evil, next_step: evil, evidence: [evil, long] }],
  };
  const harmless = () => {
    expect(document.querySelectorAll("img, script, iframe, object")).toHaveLength(0);
    expect(document.body.textContent).not.toContain("\u202E");
    expect(document.body.textContent).toContain(shown);
    for (const element of document.querySelectorAll("main *")) {
      for (const { name, value } of element.attributes) {
        expect(name.startsWith("on")).toBe(false);
        expect(value).not.toContain("alert");
      }
    }
    // Long words break because of this class, see files.test.ts.
    expect(screen.getByRole("heading", { level: 1 }).closest(".any")).not.toBeNull();
  };

  it("stays text on the private page", async () => {
    const last_result = {
      ...api.broken.last_result, summary: evil, next_step: evil, note: evil, evidence: [evil, long],
      final_address: `javascript:${evil}`, cause: { name: evil, confidence: evil, basis: evil }, checked_at: evil,
    };
    serve({ "GET /api/watch": watch({ ...api.broken, host: evil, address: evil, last_result, incidents: [incident] }) });
    go(`/manage#${TOKEN}`);
    render(<Manage />);
    await title(shown);
    harmless();
  });

  it("stays text on the public pages", async () => {
    const body = { ...api.openStatus, host: evil, incidents: [incident] };
    serve({ [`GET /api/status/${PUBLIC_ID}`]: { body } });
    go(`/status/${PUBLIC_ID}/1798918240`);
    const { unmount } = render(<PublicStatus />);
    await title(shown);
    harmless();
    unmount();
    render(<OneIncident />);
    await screen.findByText(shown, { selector: "a" });
    harmless();
  });

  it("stays text in an error", async () => {
    serve({ "POST /api/watches": fail("address_has_secret", 422, evil) });
    go("/watch#site=x");
    render(<WatchASite />);
    await screen.findByLabelText("Address to watch");
    await press("Start watching");
    await screen.findByRole("alert");
    expect(document.querySelectorAll("main img, main script")).toHaveLength(0);
  });

  it.each([
    ["an unknown state", { ...api.status, state: evil }],
    ["a time that is none", { ...api.status, ends_at: evil }],
    ["a day that is none", { ...api.status, days: [{ ...api.status.days[0], day: evil }] }],
    ["no list of incidents", { ...api.status, incidents: null }],
  ])("is refused as %s", (_, body) => {
    expect(() => readStatus(body)).toThrow();
  });
  it("is refused as an id that would end up in an address", () => {
    expect(() => readWatch({ watch: { ...api.broken, public_id: "../x" } })).toThrow();
    expect(() => readWatch({ watch: { ...api.broken, channels: [{ ...api.active, id: "../x" }] } })).toThrow();
    expect(() => readWatch({ watch: { ...api.broken, channels: [{ ...api.active, kind: "constructor" }] } })).toThrow();
  });
});

describe("the words", () => {
  const codes = [
    "bad_request", "address_not_allowed", "address_has_secret", "robots_refused", "opted_out", "watches_full",
    "site_watches_full", "watch_limit", "link_not_valid", "not_found", "watch_ended", "no_such_channel",
    "channels_full", "webhook_not_valid", "channel_refused", "code_limit", "code_wrong", "code_expired",
    "watching_off", "paused", "offline", "unavailable", "visitor_limit", "site_limit", "daily_limit", "busy",
  ] as const;
  it("cover every error, each with what happened and what to do", () => {
    const titles = codes.map((code) => {
      const said = watchRefusal({ code, message: "The API says why.", retryAt: null });
      expect(said.what).toMatch(/[.!?]/);
      expect(said.next).toMatch(/\.$/);
      return said.title;
    });
    expect(new Set(titles).size).toBe(codes.length);
  });
  it("say when to try again", () => {
    const now = new Date("2027-01-02T19:00:00Z");
    for (const code of ["watch_limit", "code_limit"] as const) {
      const said = watchRefusal({ code, message: "x.", retryAt: "2027-01-02T22:00:00Z" }, now);
      expect(said.next).toMatch(/^Try again in about 3 hours, at /);
    }
  });
  it("call an error that only the timer can meet a fault of Helix", async () => {
    for (const code of ["not_allowed", "watching_late", "cross_site"]) {
      serve({ "GET /api/watch": fail(code, 503) });
      go(`/manage#${TOKEN}`);
      const { unmount } = render(<Manage />);
      await title("Helix itself is not working");
      unmount();
    }
  });

  it("count the days truthfully", () => {
    const now = new Date("2027-01-10T12:00:00Z");
    const day = (name: string, working: number, broken: number, could_not_check = 0) => ({ day: name, working, broken, could_not_check });
    const marks = lastDays([day("2027-01-10", 3, 0), day("2027-01-09", 3, 1), day("2027-01-08", 0, 0, 4), day("2026-01-01", 1, 0)], now);
    expect(marks).toHaveLength(90);
    expect(marks.slice(-4).map(({ look }) => look)).toEqual(["blank", "unsure", "bad", "good"]);
    expect(aboutDays(marks)).toBe(
      "Helix looked on 3 days and saw the site broken on 1 of them. On 1 day it could never tell. The other 87 days are blank because nobody was looking. They do not count as working days.",
    );
  });

  it("do not warn about the end too early, or after it", () => {
    const now = Date.parse("2027-03-25T00:00:00Z");
    const facts = readWatch({ watch: api.working });
    expect(endsSoon(facts, now)).toBe(false);
    expect(endsSoon(facts, now + 2 * 86_400_000)).toBe(true);
    expect(endsSoon({ ...facts, state: "ended" }, now + 2 * 86_400_000)).toBe(false);
  });

  it("explain a site that answers again before its incident is closed", () => {
    expect(aboutState(readWatch({ watch: { ...api.broken, state: "working" } }))).toMatch(/two good answers in a row/);
  });

  it("show the address of the watch where the engine hid a part of it", () => {
    const hidden = "http://[hidden]/cart";
    const last_result = { ...api.working.last_result, address: hidden, final_address: hidden };
    const { lastResult, address } = readWatch({ watch: { ...api.working, last_result } });
    expect(JSON.stringify(explain(lastResult!, address))).not.toContain("hidden");
  });
});

describe("about the checks", () => {
  it("speaks of watching only while it is on", async () => {
    serve({}, { ...api.limits, most: 26 });
    const { unmount } = render(<AboutTheChecks />);
    expect(await screen.findByRole("heading", { name: "Watching a site" })).toBeVisible();
    expect(screen.getByText(/^26 sites at a time/)).toBeVisible();
    expect(screen.getByText(/15 to 45 minutes apart/)).toBeVisible();
    expect(screen.getByText("helix-watcher")).toBeVisible();
    expect(screen.getByText(/results for 90 days, the incidents for a year/)).toBeVisible();
    unmount();
    serve({}, { on: false });
    render(<AboutTheChecks />);
    await screen.findByText("Virginia, USA");
    expect(document.querySelector("main")?.textContent).not.toMatch(/watching|a watch|ntfy|robots\.txt/i);
  });
});
