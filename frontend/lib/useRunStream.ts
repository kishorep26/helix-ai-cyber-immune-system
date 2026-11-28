"use client";

import { useEffect, useState } from "react";

import { api } from "./api";
import { mergeSteps } from "./steps";
import type { RunStatus, RunStep } from "./types";

interface StreamState {
  runId: string | null;
  steps: RunStep[];
  status: RunStatus | null;
  connected: boolean;
  ended: boolean;
}

const EMPTY: StreamState = { runId: null, steps: [], status: null, connected: false, ended: false };

/**
 * Live trace of one agent run over Server-Sent Events (replays history, then streams).
 * Steps carry `id: <seq>`, so when the server closes the stream (serverless time limits) the
 * browser reconnects with Last-Event-ID and continues. `end` means nothing more can happen.
 */
export function useRunStream(runId: string | null) {
  const [state, setState] = useState<StreamState>(EMPTY);

  useEffect(() => {
    if (!runId) return;
    // Every update is scoped to this runId, so stale events from a previous run are ignored.
    const update = (fn: (s: StreamState) => StreamState) =>
      setState((prev) => fn(prev.runId === runId ? prev : { ...EMPTY, runId }));
    const source = new EventSource(api.runStreamUrl(runId), { withCredentials: true });
    source.onopen = () => update((s) => ({ ...s, connected: true }));
    source.onerror = () => update((s) => ({ ...s, connected: false })); // auto-reconnects
    source.addEventListener("step", (e) => {
      const step = JSON.parse((e as MessageEvent<string>).data) as RunStep;
      update((s) => ({ ...s, steps: mergeSteps(s.steps, [step]) }));
    });
    source.addEventListener("run", (e) => {
      const data = JSON.parse((e as MessageEvent<string>).data) as { status: RunStatus };
      update((s) => ({ ...s, status: data.status }));
    });
    source.addEventListener("end", (e) => {
      const data = JSON.parse((e as MessageEvent<string>).data) as { status: RunStatus };
      source.close(); // stop the browser from reconnecting to a finished run
      update((s) => ({ ...s, status: data.status, connected: false, ended: true }));
    });
    return () => source.close();
  }, [runId]);

  return state.runId === runId && runId !== null ? state : { ...EMPTY, runId };
}
