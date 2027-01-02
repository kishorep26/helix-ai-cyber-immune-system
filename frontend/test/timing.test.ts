import { STEP_KEYS, type Timings } from "@/lib/api";
import { describe as say, timeBar, type Bar } from "@/lib/timing";

import { recorded, type Name } from "./results";

const times = (...ms: number[]) =>
  Object.fromEntries(STEP_KEYS.map((key, index) => [key, ms[index]])) as Timings;
const bar = (timings: Timings, failed = -1) => timeBar(timings, failed) as Bar;

describe("the time bar", () => {
  it.each<Name>(["working", "slow", "broken"])("draws every step of %s at its true size", (name) => {
    const timings = recorded(name).timings as Timings;
    const sum = STEP_KEYS.reduce((all, key) => all + timings[key], 0);
    const { parts } = bar(timings);
    STEP_KEYS.forEach((key, index) => {
      expect(parts[index].size).toBeCloseTo((timings[key] / sum) * 100, 9);
    });
    expect(parts[4].from + parts[4].size).toBeCloseTo(100, 9);
  });

  it("never enlarges a tiny step", () => {
    expect(bar(times(1, 1, 1, 99_996, 1)).parts[0].size).toBeCloseTo(0.001, 9);
  });

  it("has labels that add up to the total, whatever is rounded", () => {
    let seed = 7;
    const random = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
    for (let round = 0; round < 500; round++) {
      const ms = STEP_KEYS.map(() => Math.round(random() ** 4 * 30_000 * 10) / 10);
      const { parts, total } = bar(times(...ms));
      expect(parts.reduce((sum, part) => sum + part.ms, 0)).toBe(total);
      expect(parts.every((part) => part.ms >= 0)).toBe(true);
    }
  });

  it.each([0.4, 3, 149, 265, 11_649, 120_000])("has a few round marks for %s ms", (end) => {
    const { ticks } = bar(times(end, 0, 0, 0, 0));
    expect(ticks.length).toBeGreaterThan(0);
    expect(ticks.length).toBeLessThanOrEqual(5);
    expect(new Set(ticks.map(({ ms }) => Math.round(ms))).size).toBe(ticks.length);
    for (const { ms, at } of ticks) expect(at).toBeCloseTo((ms / end) * 100, 6);
  });

  it("draws nothing when there is no time", () => {
    expect(timeBar(times(0, 0, 0, 0, 0), -1)).toBeNull();
  });

  it("says that http has no certificate step", () => {
    expect(bar(times(3, 20, 0, 60, 1)).parts[2].state).toBe("not used");
    expect(bar(times(3, 20, 0, 0, 0), 1).parts[2].state).toBe("not reached");
  });
});

describe("the step that failed", () => {
  const states = (timings: Timings, failed: number) =>
    bar(timings, failed).parts.map((part) => part.state);
  it("is the last one that was reached", () => {
    expect(states(times(9, 20, 0, 0, 0), 1)).toEqual([
      "done", "failed", "not reached", "not reached", "not reached",
    ]);
  });
  it("can have taken no time at all", () => {
    expect(states(times(9, 0, 0, 0, 0), 1)[1]).toBe("failed");
  });
  it("does not hide the later steps of the requests before a redirect", () => {
    expect(states(times(9, 20, 30, 50, 2), 1)).toEqual(["done", "failed", "done", "done", "done"]);
  });
  it("shows http without a certificate step, also when waiting failed", () => {
    expect(states(times(9, 20, 0, 9_000, 0), 3)).toEqual([
      "done", "done", "not used", "failed", "not reached",
    ]);
  });
  it.each([[[0, 0, 0, 0, 0]], [[1e308, 1e308, 1e308, 0, 0]], [[1e-9, 0, 0, 0, 0]]])(
    "never draws outside the bar for %s",
    (ms) => {
      for (const part of timeBar(times(...ms), 0)?.parts ?? []) {
        expect(part.from + part.size).toBeLessThanOrEqual(100.001);
        expect(Number.isFinite(part.from) && Number.isFinite(part.size)).toBe(true);
      }
    },
  );
});

describe("the sentence under the bar", () => {
  it("names the longest step", () => {
    expect(say(bar(recorded("broken").timings as Timings))).toBe(
      "The longest step was waiting, at 53 ms of 149.",
    );
  });
  it("explains a bar that is nearly all one step", () => {
    expect(say(bar(recorded("slow").timings as Timings))).toContain(
      "Waiting took 11,558 of the 11,649 ms. The four other steps took 91 ms together.",
    );
  });
  it("says where a check stopped", () => {
    expect(say(bar(times(9, 1, 0, 0, 0), 1))).toBe(
      "The check stopped at connection. The steps after it never started.",
    );
  });
  it("says when that was after a redirect", () => {
    expect(say(bar(times(9, 20, 30, 50, 2), 1))).toBe(
      "The check stopped at connection, after a redirect. Each step is the sum over all requests.",
    );
  });
});
