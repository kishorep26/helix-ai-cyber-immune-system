"use client";

import { RefreshCw } from "lucide-react";

import { useRunStream } from "@/lib/useRunStream";
import type { IncidentDetail as Detail } from "@/lib/types";

import { ActionCard } from "./ActionCard";
import { StatusBadge } from "./StatusBadge";
import { Timeline } from "./Timeline";

export function IncidentDetail({
  incident,
  onDecide,
  onReinvestigate,
}: {
  incident: Detail;
  onDecide: (actionId: string, approve: boolean) => Promise<void>;
  onReinvestigate: () => Promise<void>;
}) {
  const run = incident.runs.at(-1) ?? null;
  const { steps, status, connected, ended } = useRunStream(run?.id ?? null);
  const diagnosis = run?.diagnosis;
  const busy = run && (run.status === "queued" || run.status === "running");

  return (
    <div className="space-y-4">
      <header className="space-y-1.5">
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge value={incident.status} />
          <span className="font-mono text-[10px] text-zinc-500">{incident.id.slice(0, 8)}</span>
          {incident.status !== "resolved" && !busy && (
            <button
              type="button"
              onClick={onReinvestigate}
              className="ml-auto inline-flex items-center gap-1 rounded border border-zinc-700 px-2 py-0.5 text-[11px] text-zinc-300 hover:border-helix hover:text-helix"
            >
              <RefreshCw className="h-3 w-3" /> Re-investigate
            </button>
          )}
        </div>
        <h2 className="font-display text-xl font-semibold tracking-wide text-zinc-50">{incident.title}</h2>
        <p className="text-xs text-zinc-500">
          Injected fault (hidden from the agent): <span className="text-zinc-300">{incident.injected_fault.title}</span>
        </p>
      </header>

      {run && (
        <section className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          {[
            ["agent", `${run.provider} · ${run.model}`],
            ["run", status ?? run.status],
            ["tool calls", String(run.tool_calls || steps.filter((s) => s.kind === "tool_call").length)],
            ["tokens", (run.input_tokens + run.output_tokens).toLocaleString()],
          ].map(([label, value]) => (
            <div key={label} className="rounded border border-zinc-800 bg-zinc-950 px-2.5 py-1.5">
              <p className="font-mono text-[9px] uppercase tracking-widest text-zinc-500">{label}</p>
              <p className="truncate text-xs text-zinc-200">{value}</p>
            </div>
          ))}
        </section>
      )}

      {diagnosis && (
        <section className="rounded border border-helix/30 bg-helix/5 p-3">
          <p className="font-mono text-[10px] uppercase tracking-widest text-helix">Diagnosis</p>
          <p className="mt-1 text-sm text-zinc-100">
            {diagnosis.root_cause_category.replaceAll("_", " ")} in{" "}
            <span className="font-mono text-helix">{diagnosis.root_cause_service}</span>{" "}
            <span className="text-xs text-zinc-500">({Math.round(diagnosis.confidence * 100)}% confidence)</span>
          </p>
          <p className="mt-1 text-xs text-zinc-300">{diagnosis.summary}</p>
          {diagnosis.evidence.length > 0 && (
            <ul className="mt-2 list-disc space-y-0.5 pl-4 text-[11px] text-zinc-400">
              {diagnosis.evidence.map((e) => (
                <li key={e}>{e}</li>
              ))}
            </ul>
          )}
        </section>
      )}

      {incident.actions.length > 0 && (
        <section className="space-y-2">
          <h3 className="font-mono text-[10px] uppercase tracking-widest text-zinc-500">Remediation</h3>
          {incident.actions.map((a) => (
            <ActionCard key={a.id} action={a} onDecide={onDecide} />
          ))}
        </section>
      )}

      {run?.error && <p className="rounded border border-rose-500/30 bg-rose-500/5 p-2 text-xs text-rose-300">{run.error}</p>}

      <section>
        <h3 className="mb-2 flex items-center gap-2 font-mono text-[10px] uppercase tracking-widest text-zinc-500">
          Investigation trace
          <span className={connected ? "h-1.5 w-1.5 rounded-full bg-emerald-400" : "h-1.5 w-1.5 rounded-full bg-zinc-600"} />
          <span className="normal-case tracking-normal">{ended ? "complete" : connected ? "live" : "reconnecting"}</span>
        </h3>
        <Timeline steps={steps} />
      </section>
    </div>
  );
}
