import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { CheckSite, problemWith } from "@/components/CheckSite";
import { hostOf } from "@/components/OptOut";
import AboutTheChecks from "@/pages/about-checks";
import Home from "@/pages/index";

import about from "./about.json";
import { raw, type Name } from "./results";

type Reply = { status?: number; body: unknown } | "offline" | "never";
const sent: { url: string; init: RequestInit }[] = [];

/** Stands in for the network: /api/about always works, the other address gives `reply`. */
function api(reply: Reply, aboutWorks = true) {
  sent.length = 0;
  vi.stubGlobal("fetch", (url: string, init: RequestInit) => {
    if (url === "/api/about") {
      return aboutWorks
        ? Promise.resolve(Response.json(about))
        : Promise.reject(new TypeError("failed"));
    }
    sent.push({ url, init });
    if (reply === "offline") return Promise.reject(new TypeError("failed"));
    if (reply === "never") return new Promise(() => {});
    return Promise.resolve(Response.json(reply.body, { status: reply.status ?? 200 }));
  });
}
const result = (name: Name, changes: object = {}, reused = false) => ({
  body: { result: { ...raw[name], ...changes }, reused, remaining: { ten_minutes: 9, day: 29 } },
});
const error = (code: string, message: string, status = 429) => ({
  status,
  body: { error: { code, message, retry_at: "2099-01-01T00:00:00+00:00" } },
});

async function check(reply: Reply, typed = "https://name.example/") {
  api(reply);
  const view = render(<CheckSite>below</CheckSite>);
  await userEvent.type(screen.getByLabelText("Address of the site"), typed);
  await userEvent.click(screen.getByRole("button", { name: "Check this site" }));
  return view;
}
const heading = (name: string) => screen.findByRole("heading", { level: 2, name });

afterEach(() => vi.unstubAllGlobals());

describe("asking", () => {
  it("sends the address as typed, with the header that other sites cannot send", async () => {
    await check("never", "  name.example/a?b=c ");
    expect(sent).toHaveLength(1);
    expect(sent[0].url).toBe("/api/check");
    expect(sent[0].init.method).toBe("POST");
    expect(sent[0].init.headers).toMatchObject({ "X-Helix-Client": "web" });
    expect(JSON.parse(String(sent[0].init.body))).toEqual({ address: "name.example/a?b=c" });
    expect(screen.queryByText("below")).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Checking" })).toBeVisible();
    expect(screen.getByText("Helix gives up at 25 s")).toBeInTheDocument();
  });

  it("does not send a second question while the first is open", async () => {
    await check("never");
    await userEvent.click(screen.getByRole("button", { name: "Check this site" }));
    expect(sent).toHaveLength(1);
  });

  it("allows sleeping services on Render more time", async () => {
    await check("never", "https://x.onrender.com/");
    expect(screen.getByText("Helix gives up at 120 s")).toBeInTheDocument();
  });

  it.each([
    ["", /Type or paste an address first/],
    ["two words", /does not look like a web address/],
    ["ftp://name.example", /http:\/\/ or https:\/\//],
  ])("says at once what is wrong with “%s”", async (typed, message) => {
    api("never");
    render(<CheckSite>below</CheckSite>);
    const box = screen.getByLabelText("Address of the site");
    if (typed) await userEvent.type(box, typed);
    await userEvent.click(screen.getByRole("button", { name: "Check this site" }));
    expect(screen.getByRole("alert")).toHaveTextContent(message);
    expect(box).toHaveFocus();
    expect(box).toHaveAccessibleDescription(message);
    expect(sent).toHaveLength(0);
  });

  it("leaves names and ports to the API", () => {
    for (const typed of ["localhost", "127.0.0.1", "name.example:8080", "bücher.example"]) {
      expect(problemWith(typed)).toBeNull();
    }
  });

  it("names the region only when the service has named it", async () => {
    api("never");
    const { unmount } = render(<CheckSite>below</CheckSite>);
    expect(await screen.findByText(/It asks from Virginia, USA\./)).toBeVisible();
    unmount();
    api("never", false);
    render(<CheckSite>below</CheckSite>);
    expect(screen.getByText(/count of visits for two days\.$/)).toBeVisible();
  });
});

describe("results", () => {
  it("shows a working site", async () => {
    await check(result("working"));
    const verdict = await heading("Working");
    await waitFor(() => expect(verdict).toHaveFocus());
    expect(screen.getByText("The site answered as it should.")).toBeVisible();
    expect(screen.getByText("265 ms in all")).toBeVisible();
    const steps = screen.getAllByRole("listitem").map((item) => item.textContent);
    expect(steps[0]).toBe("Name lookup 100 ms Finding the server");
    expect(steps).toHaveLength(5);
  });

  it("shows a site that works after a slow start", async () => {
    await check(result("slow"));
    await heading("Working");
    expect(screen.getByText(/first try failed and the second took 11.6 seconds/)).toBeVisible();
    expect(screen.getByText(/Free Render services go to sleep/)).toBeVisible();
    expect(screen.getByText(/Failed at first \(status 520/)).toBeVisible();
  });

  it("shows a broken site with its cause", async () => {
    await check(result("broken"));
    await heading("Broken");
    expect(
      screen.getByText("The site is deployed on Vercel, but this page is not part of it."),
    ).toBeVisible();
    expect(screen.getByText(/^Confidence: high\./)).toBeVisible();
    expect(screen.getByText("response header x-vercel-error: NOT_FOUND")).toBeVisible();
    expect(screen.getByText("2 of 2 failed")).toBeVisible();
    expect(screen.getByText("2027-01-01 01:08:47 UTC")).toBeVisible();
  });

  it("says when the cause is not known, and does not draw missing times", async () => {
    await check(result("unknown"));
    await heading("Broken");
    expect(screen.getByText(/^Not known\. The app answered with an error \(500\)/)).toBeVisible();
    expect(screen.getByText(/^Confidence: low\./)).toBeVisible();
    expect(screen.getByText(/No times were recorded/)).toBeVisible();
    expect(screen.getByText("500, expected 200 to 299")).toBeVisible();
  });

  it("keeps a fault of its own apart from one of the site", async () => {
    await check(result("unsure"));
    await heading("Could not check");
    expect(screen.getByText(/stopped at connection/)).toBeVisible();
    expect(screen.getAllByText("Not reached")).toHaveLength(3);
    expect(screen.queryByText(/^Confidence/)).not.toBeInTheDocument();
  });

  it("names the step that failed, as the engine saw it", async () => {
    await check(
      result("broken", {
        status: null,
        final_address: null,
        timings_ms: { lookup: 9, connect: 20, tls: 30, wait: 50, read: 2, total: 111 },
        stopped_at: "tls",
      }),
    );
    await heading("Broken");
    expect(screen.getByText(/stopped at security, after a redirect/)).toBeVisible();
    expect(screen.queryByText("Not reached")).not.toBeInTheDocument();
  });

  it("does not claim to have seen a circle when a redirect leads nowhere", async () => {
    await check(result("unknown", { status: 302, summary: "The site answered with status 302 instead of its page" }));
    await heading("Broken");
    expect(screen.queryByText(/kept sending Helix/)).not.toBeInTheDocument();
    expect(screen.getByText(/^Not known\./)).toBeVisible();
  });

  it("shows invisible and reversing characters as what they are", async () => {
    await check(
      error("address_not_allowed", "This is not a complete web address.", 422),
      "https://name.example/\u202Egnp.exe",
    );
    await heading("Not allowed");
    expect(document.querySelector(".result")?.textContent).not.toContain("\u202E");
    expect(screen.getAllByText("https://name.example/\uFFFDgnp.exe").length).toBeGreaterThan(0);
  });

  it("says when a result is an earlier one, and from when", async () => {
    await check(result("working", {}, true));
    await heading("Working");
    expect(screen.getByText(/This result is from 2027-01-01 01:08:37 UTC/)).toBeVisible();
  });

  it("explains redirects, whose times are added up", async () => {
    await check(result("working", { final_address: "https://www.name.example/" }));
    await heading("Working");
    expect(screen.getByText("https://www.name.example/")).toBeVisible();
    expect(screen.getByText(/sum over all its requests/)).toBeVisible();
  });

  it("shows an address that is not allowed", async () => {
    await check(
      error("address_not_allowed", "Helix finds sites by name, not by IP address.", 422),
      "http://127.0.0.1/",
    );
    await heading("Not allowed");
    expect(screen.getByText("Helix finds sites by name, not by IP address.")).toBeVisible();
    expect(screen.queryByText("Set it up on GitHub")).not.toBeInTheDocument();
  });
});

describe("no result", () => {
  it.each([
    ["visitor_limit", "You have used your checks for now"],
    ["site_limit", "This site was checked often just now"],
    ["daily_limit", "All checks are used up for now"],
    ["busy", "Helix is busy"],
    ["opted_out", "This site asked Helix to stay away"],
    ["paused", "Helix is paused"],
    ["unavailable", "Helix itself is not working"],
    ["something_new", "Helix itself is not working"],
  ])("explains %s", async (code, title) => {
    await check(error(code, "The API says why."));
    await waitFor(async () => expect(await heading(title)).toHaveFocus());
  });

  it("says when to try again", async () => {
    await check(error("visitor_limit", "You have used your 10 checks for 10 minutes."));
    expect(await screen.findByText(/You have used your 10 checks for 10 minutes/)).toBeVisible();
    expect(screen.getByText(/^Try again in about \d+ hours, at /)).toBeVisible();
  });

  it("puts a question the API could not read back into the box", async () => {
    await check(error("bad_request", "The request is too large.", 400));
    expect(await screen.findByRole("alert")).toHaveTextContent("The request is too large.");
  });

  it.each([
    ["an answer that is not JSON", new Response("<h1>Bad gateway</h1>", { status: 502 })],
    ["a result without a verdict", Response.json({ result: { verdict: "fine" } })],
    ["an empty answer", Response.json(null)],
    ["a refusal by the firewall", new Response("Too many", { status: 429 }), /used your checks/],
  ])("survives %s", async (_, response, title: RegExp = /Helix itself is not working/) => {
    api("never");
    const before = globalThis.fetch;
    vi.stubGlobal("fetch", (url: string, init: RequestInit) =>
      url === "/api/check" ? Promise.resolve(response) : before(url, init),
    );
    render(<CheckSite>below</CheckSite>);
    await userEvent.type(screen.getByLabelText("Address of the site"), "name.example{Enter}");
    expect(await screen.findByRole("heading", { level: 2, name: title })).toBeVisible();
  });

  it("tells a visitor who is offline", async () => {
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    await check("offline");
    await heading("You seem to be offline");
    vi.restoreAllMocks();
  });
});

describe("hostile text from a checked site", () => {
  const evil = `"><img src=x onerror=alert(1)><script>alert(2)</script><a href="javascript:alert(3)">x</a>`;

  it("stays text in every field", async () => {
    const { container } = await check(
      result("broken", {
        summary: evil,
        next_step: evil,
        note: evil,
        evidence: [evil, `response header x: ${evil}`, `TLSv1.3, certificate from ${evil}`],
        address: `https://name.example/${evil}`,
        final_address: `javascript:${evil}`,
        cause: { name: evil, confidence: evil, basis: evil },
        checked_at: evil,
      }),
      `https://name.example/${evil.replaceAll(" ", "")}`,
    );
    await heading("Broken");
    const shown = container.querySelector(".result") as HTMLElement;
    expect(shown.querySelectorAll("img, script, iframe, object")).toHaveLength(0);
    expect(within(shown).getAllByText(evil).length).toBeGreaterThan(0);
    // The only link is Helix's own.
    expect([...shown.querySelectorAll("a")].map((link) => link.getAttribute("href"))).toEqual([
      "https://github.com/kishorep26/helix#set-it-up-in-five-minutes",
    ]);
    for (const element of shown.querySelectorAll("*")) {
      for (const { name, value } of element.attributes) {
        expect(name.startsWith("on")).toBe(false);
        expect(value).not.toContain("alert");
      }
    }
  });
});

describe("the pages", () => {
  it("has a first screen that promises nothing it cannot do", () => {
    api("never");
    const { container } = render(<Home />);
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
      "Is your site broken, and why?",
    );
    expect(container.textContent).not.toMatch(/simulat|demo|watch this site|status page/i);
  });

  it("takes every limit on the page about the checks from the API", async () => {
    api("never");
    const { unmount } = render(<AboutTheChecks />);
    expect(await screen.findByText(/^11 checks in 10 minutes and 31 in 24 hours/)).toBeVisible();
    expect(screen.getByText("301 checks in 24 hours")).toBeVisible();
    expect(screen.getByText(/^7 checks in 10 minutes, and 30 for all sites on one server/)).toBeVisible();
    expect(screen.getByText(/^5 checks for everyone together, 2 of them for one visitor/)).toBeVisible();
    expect(screen.getByText(/257 KB/)).toBeVisible();
    expect(screen.queryByText(/can forget this/)).not.toBeInTheDocument();
    expect(screen.getByText("Virginia, USA")).toBeVisible();
    expect(screen.getByText(`User-Agent: ${about.user_agent}`)).toBeVisible();
    unmount();
    api("never", false);
    render(<AboutTheChecks />);
    expect((await screen.findAllByText(/cannot be reached right now/)).length).toBeGreaterThan(3);
  });

  it("says so when opt-outs do not last", async () => {
    api("never");
    const before = globalThis.fetch;
    const body = { ...about, opt_out: { ...about.opt_out, lasting: false } };
    vi.stubGlobal("fetch", (url: string, init: RequestInit) =>
      url === "/api/about" ? Promise.resolve(Response.json(body)) : before(url, init),
    );
    render(<AboutTheChecks />);
    expect(await screen.findByText(/can forget this/)).toBeVisible();
  });

  it("asks Helix to read the file of a site", async () => {
    const message = "The file /.well-known/helix.txt does not exist. Nothing was changed.";
    api({ body: { host: "name.example", changed: false, blocked: false, message } });
    render(<AboutTheChecks />);
    await userEvent.type(screen.getByLabelText("Your site"), "https://name.example/page");
    await userEvent.click(screen.getByRole("button", { name: "Read my file" }));
    expect(await screen.findByText(/does not exist/)).toHaveTextContent(`Not done. ${message}`);
    expect(JSON.parse(String(sent[0].init.body))).toEqual({ host: "name.example" });
    expect(sent[0].url).toBe("/api/opt-out");
  });

  it("takes the name out of whatever was pasted", () => {
    expect(hostOf("name.example")).toBe("name.example");
    expect(hostOf("https://Name.example:443/a?b")).toBe("name.example");
    expect(hostOf("not a name")).toBe("not a name");
  });
});
