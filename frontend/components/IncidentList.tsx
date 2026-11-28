import clsx from "clsx";

import { timeOf } from "@/lib/steps";
import type { IncidentSummary } from "@/lib/types";

import { StatusBadge } from "./StatusBadge";

export function IncidentList({
  incidents,
  selectedId,
  onSelect,
}: {
  incidents: IncidentSummary[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  if (incidents.length === 0) {
    return (
      <p className="px-1 py-6 text-center text-xs text-zinc-500">
        No incidents yet. Inject a fault to fire an alert.
      </p>
    );
  }
  return (
    <ul className="space-y-1.5">
      {incidents.map((i) => (
        <li key={i.id}>
          <button
            type="button"
            onClick={() => onSelect(i.id)}
            className={clsx(
              "w-full rounded border px-2.5 py-2 text-left transition",
              i.id === selectedId
                ? "border-helix/60 bg-helix/10"
                : "border-zinc-800 bg-zinc-950 hover:border-zinc-600",
            )}
          >
            <div className="flex items-center justify-between gap-2">
              <StatusBadge value={i.status} />
              <span className="font-mono text-[10px] text-zinc-500">{timeOf(i.created_at)}</span>
            </div>
            <p className="mt-1 line-clamp-2 text-xs text-zinc-200">{i.title}</p>
            {i.pending_approvals > 0 && (
              <p className="mt-1 font-mono text-[10px] text-amber-300">
                {i.pending_approvals} action{i.pending_approvals > 1 ? "s" : ""} awaiting approval
              </p>
            )}
          </button>
        </li>
      ))}
    </ul>
  );
}
