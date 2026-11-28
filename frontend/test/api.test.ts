import { api, ApiError } from "@/lib/api";

describe("api client", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("posts fault injections as JSON", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ id: "i1" }), { status: 201 }));
    vi.stubGlobal("fetch", fetchMock);
    await api.injectFault("checkout-bad-deploy");
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("http://localhost:8000/api/incidents");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({ scenario_id: "checkout-bad-deploy" });
    expect(init.headers["X-Helix-Client"]).toBe("web"); // CSRF header
    expect(init.credentials).toBe("include"); // visitor cookie in the public demo
  });

  it("starts a re-investigation with a JSON body, never a bare POST", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ id: "r1" }), { status: 201 }));
    vi.stubGlobal("fetch", fetchMock);
    await api.reinvestigate("i1");
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("http://localhost:8000/api/incidents/i1/runs");
    expect(init.body).toBe("{}");
    expect(init.headers["Content-Type"]).toBe("application/json");
  });

  it("surfaces FastAPI error details", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "action is executed" }), { status: 409 })),
    );
    await expect(api.decide("a1", true)).rejects.toEqual(new ApiError(409, "action is executed"));
  });
});
