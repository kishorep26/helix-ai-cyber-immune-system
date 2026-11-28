import { act, render } from "@testing-library/react";

import { api } from "@/lib/api";
import { useTickDriver } from "@/lib/useTickDriver";

function Driver({ active, onProgress }: { active: boolean; onProgress: () => void }) {
  useTickDriver(active, onProgress);
  return null;
}

describe("useTickDriver", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("ticks back-to-back while the server has more work, and stops when inactive", async () => {
    const tick = vi
      .spyOn(api, "tick")
      .mockResolvedValueOnce({ processed: ["yielded"], more: true })
      .mockResolvedValueOnce({ processed: ["done"], more: false })
      .mockResolvedValue({ processed: [], more: false });
    const onProgress = vi.fn();
    const { rerender } = render(<Driver active onProgress={onProgress} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(400);
    });
    expect(tick).toHaveBeenCalledTimes(2);
    expect(onProgress).toHaveBeenCalledTimes(2);
    rerender(<Driver active={false} onProgress={onProgress} />);
    const calls = tick.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(tick.mock.calls.length).toBeLessThanOrEqual(calls + 1);
  });

  it("does nothing when inactive", async () => {
    const tick = vi.spyOn(api, "tick").mockResolvedValue({ processed: [], more: false });
    render(<Driver active={false} onProgress={vi.fn()} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(tick).not.toHaveBeenCalled();
  });
});
