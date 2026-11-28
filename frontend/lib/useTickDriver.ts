"use client";

import { useEffect } from "react";

import { api } from "./api";

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * Serverless mode has no background worker: work advances one bounded slice per
 * `POST /api/tick`. While something on screen is in progress, this hook keeps ticking
 * (back-to-back while the server reports more work, slowly otherwise). Closing the tab simply
 * pauses the run; the next tick, from anyone, resumes it from its persisted state.
 */
export function useTickDriver(active: boolean, onProgress: () => void) {
  useEffect(() => {
    if (!active) return;
    let stopped = false;
    void (async () => {
      while (!stopped) {
        let delay = 3000;
        try {
          const result = await api.tick();
          if (result.processed.length > 0) onProgress();
          if (result.more) delay = 300;
        } catch {
          delay = 5000; // rate limited or offline: back off
        }
        await sleep(delay);
      }
    })();
    return () => {
      stopped = true;
    };
  }, [active, onProgress]);
}
