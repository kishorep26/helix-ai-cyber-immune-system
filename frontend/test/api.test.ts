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
  });

  it("surfaces FastAPI error details", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "action is executed" }), { status: 409 })),
    );
    await expect(api.decide("a1", true)).rejects.toEqual(new ApiError(409, "action is executed"));
  });
});
