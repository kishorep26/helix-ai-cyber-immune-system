"use client";

import { Zap } from "lucide-react";
import { useState } from "react";

import type { Scenario } from "@/lib/types";

export function FaultInjector({
  scenarios,
  onInject,
}: {
  scenarios: Scenario[];
  onInject: (scenarioId: string) => Promise<void>;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  return (
    <ul className="space-y-1.5">
      {scenarios.map((s) => (
        <li key={s.id}>
          <button
            type="button"
            disabled={busy !== null}
            onClick={async () => {
              setBusy(s.id);
              try {
                await onInject(s.id);
              } finally {
                setBusy(null);
              }
            }}
            className="group flex w-full items-start gap-2 rounded border border-zinc-800 bg-zinc-950 px-2.5 py-2 text-left transition hover:border-helix/50 hover:bg-helix/5 disabled:opacity-50"
            title={s.description}
          >
            <Zap className="mt-0.5 h-3.5 w-3.5 shrink-0 text-zinc-500 group-hover:text-helix" />
            <span className="min-w-0">
              <span className="block truncate text-xs text-zinc-200">{s.title}</span>
              <span className="block font-mono text-[10px] text-zinc-500">
                {busy === s.id ? "injecting…" : `${s.severity} · ${s.alert_service}`}
              </span>
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}
