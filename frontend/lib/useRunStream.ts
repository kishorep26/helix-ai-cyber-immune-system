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
}

const EMPTY: StreamState = { runId: null, steps: [], status: null, connected: false };

/** Live trace of one agent run over Server-Sent Events (replays history, then streams). */
export function useRunStream(runId: string | null) {
  const [state, setState] = useState<StreamState>(EMPTY);

  useEffect(() => {
    if (!runId) return;
    // Every update is scoped to this runId, so stale events from a previous run are ignored.
    const update = (fn: (s: StreamState) => StreamState) =>
      setState((prev) => fn(prev.runId === runId ? prev : { ...EMPTY, runId }));
    const source = new EventSource(api.runStreamUrl(runId));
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
    return () => source.close();
  }, [runId]);

  return state.runId === runId && runId !== null ? state : { ...EMPTY, runId };
}
