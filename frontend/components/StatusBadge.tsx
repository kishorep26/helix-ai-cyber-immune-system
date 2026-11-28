import clsx from "clsx";

const STYLES: Record<string, string> = {
  healthy: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  resolved: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  completed: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  executed: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  degraded: "border-amber-400/40 bg-amber-400/10 text-amber-300",
  awaiting_approval: "border-amber-400/40 bg-amber-400/10 text-amber-300",
  pending_approval: "border-amber-400/40 bg-amber-400/10 text-amber-300",
  medium: "border-amber-400/40 bg-amber-400/10 text-amber-300",
  investigating: "border-helix/40 bg-helix/10 text-helix",
  running: "border-helix/40 bg-helix/10 text-helix",
  queued: "border-helix/40 bg-helix/10 text-helix",
  low: "border-sky-400/40 bg-sky-400/10 text-sky-300",
  critical: "border-rose-500/40 bg-rose-500/10 text-rose-300",
  failed: "border-rose-500/40 bg-rose-500/10 text-rose-300",
  high: "border-rose-500/40 bg-rose-500/10 text-rose-300",
  blocked: "border-rose-500/40 bg-rose-500/10 text-rose-300",
  budget_exceeded: "border-rose-500/40 bg-rose-500/10 text-rose-300",
};

export function StatusBadge({ value, className }: { value: string; className?: string }) {
  return (
    <span
      className={clsx(
        "inline-flex items-center rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-wider",
        STYLES[value] ?? "border-zinc-600 bg-zinc-800 text-zinc-300",
        className,
      )}
    >
      {value.replaceAll("_", " ")}
    </span>
  );
}
