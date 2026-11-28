"use client";

import { Check, X } from "lucide-react";
import { useState } from "react";

import type { Action } from "@/lib/types";

import { StatusBadge } from "./StatusBadge";

export function ActionCard({
  action,
  onDecide,
}: {
  action: Action;
  onDecide: (actionId: string, approve: boolean) => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const params = Object.keys(action.params).length ? JSON.stringify(action.params) : "";

  async function decide(approve: boolean) {
    setBusy(true);
    setError(null);
    try {
      await onDecide(action.id, approve);
    } catch (e) {
      setError(e instanceof Error ? e.message : "request failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="rounded border border-zinc-800 bg-zinc-950 p-3" data-testid="action-card">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-xs text-zinc-100">
          {action.type}({action.target}) {params}
        </span>
        <StatusBadge value={action.risk} />
        <StatusBadge value={action.status} className="ml-auto" />
      </div>
      {action.rationale && <p className="mt-1.5 text-xs text-zinc-400">{action.rationale}</p>}
      <p className="mt-1 font-mono text-[10px] text-zinc-500">policy: {action.policy_reason}</p>
      {action.result && (
        <p className="mt-1 text-[11px] text-zinc-300">
          {String(action.result.message ?? action.result.error ?? "")}
        </p>
      )}
      {action.status === "pending_approval" && (
        <div className="mt-2.5 flex gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => decide(true)}
            className="inline-flex items-center gap-1 rounded bg-helix px-2.5 py-1 text-xs font-semibold text-black transition hover:brightness-110 disabled:opacity-50"
          >
            <Check className="h-3.5 w-3.5" /> Approve
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => decide(false)}
            className="inline-flex items-center gap-1 rounded border border-zinc-700 px-2.5 py-1 text-xs text-zinc-300 transition hover:border-rose-400 hover:text-rose-300 disabled:opacity-50"
          >
            <X className="h-3.5 w-3.5" /> Reject
          </button>
        </div>
      )}
      {error && <p className="mt-1.5 text-[11px] text-rose-300">{error}</p>}
    </div>
  );
}
