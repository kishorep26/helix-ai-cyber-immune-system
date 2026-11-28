import { formatArgs, mergeSteps, summarizeResult } from "@/lib/steps";
import type { RunStep } from "@/lib/types";

const step = (seq: number, kind: RunStep["kind"] = "tool_call"): RunStep => ({
  run_id: "r1",
  seq,
  kind,
  name: null,
  payload: {},
  created_at: "2026-01-15T14:00:00Z",
});

describe("mergeSteps", () => {
  it("dedupes by seq and keeps order when replay and live events overlap", () => {
    const merged = mergeSteps([step(1), step(2)], [step(3), step(2), step(5), step(4)]);
    expect(merged.map((s) => s.seq)).toEqual([1, 2, 3, 4, 5]);
  });

  it("returns the same array when nothing arrives", () => {
    const current = [step(1)];
    expect(mergeSteps(current, [])).toBe(current);
  });
});

describe("formatting", () => {
  it("formats tool arguments and skips nulls", () => {
    expect(formatArgs({ service: "checkout-api", level: null, limit: 5 })).toBe(
      "service=checkout-api, limit=5",
    );
  });

  it("truncates long results", () => {
    expect(summarizeResult("x".repeat(300), 10)).toBe(`${"x".repeat(10)}…`);
  });
});
