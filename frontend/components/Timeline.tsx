import {
  AlertTriangle,
  Brain,
  CheckCircle2,
  Gavel,
  RotateCcw,
  ShieldAlert,
  Terminal,
  Wrench,
} from "lucide-react";
import type { ComponentType } from "react";

import { formatArgs, summarizeResult, timeOf } from "@/lib/steps";
import type { RunStep } from "@/lib/types";

const ICONS: Record<string, ComponentType<{ className?: string }>> = {
  llm_turn: Brain,
  tool_call: Terminal,
  retry: RotateCcw,
  nudge: AlertTriangle,
  diagnosis: CheckCircle2,
  error: ShieldAlert,
  policy: Gavel,
  action: Wrench,
  note: AlertTriangle,
};

function StepBody({ step }: { step: RunStep }) {
  const p = step.payload;
  switch (step.kind) {
    case "llm_turn": {
      const calls = (p.tool_calls as { name: string }[] | undefined) ?? [];
      return (
        <>
          {typeof p.text === "string" && p.text && <p className="text-zinc-300">{p.text}</p>}
          <p className="font-mono text-[10px] text-zinc-500">
            {calls.length ? `→ ${calls.map((c) => c.name).join(", ")}` : String(p.stop_reason)}
            {" · "}
            {Number(p.input_tokens ?? 0) + Number(p.output_tokens ?? 0)} tok · {String(p.latency_ms)} ms
          </p>
        </>
      );
    }
    case "tool_call":
      return (
        <>
          <p className="font-mono text-[11px] text-helix">
            {step.name}({formatArgs(p.arguments)})
          </p>
          <p className={p.is_error ? "font-mono text-[10px] text-rose-300" : "font-mono text-[10px] text-zinc-500"}>
            {summarizeResult(p.result)}
          </p>
        </>
      );
    case "diagnosis":
      return (
        <p className="text-zinc-200">
          Diagnosis: <span className="text-helix">{String(p.root_cause_category)}</span> in{" "}
          <span className="text-helix">{String(p.root_cause_service)}</span> (confidence{" "}
          {Math.round(Number(p.confidence) * 100)}%)
        </p>
      );
    case "policy":
      return (
        <p className="text-zinc-300">
          Policy: <span className="font-mono">{String(p.type)}({String(p.target)})</span> is{" "}
          {String(p.risk)} risk → <span className="text-amber-300">{String(p.decision).replaceAll("_", " ")}</span>
          <span className="block font-mono text-[10px] text-zinc-500">{String(p.reason)}</span>
        </p>
      );
    case "action":
      return (
        <p className={p.fault_resolved ? "text-emerald-300" : "text-zinc-300"}>
          Executed <span className="font-mono">{String(p.type)}({String(p.target)})</span>
          {p.decided_by ? ` · approved by ${String(p.decided_by)}` : ""}
          <span className="block text-[11px] text-zinc-400">{String(p.message ?? p.error ?? "")}</span>
        </p>
      );
    case "retry":
      return <p className="text-amber-300">Transient error, retrying in {String(p.delay_s)}s: {summarizeResult(p.error, 120)}</p>;
    case "error":
      return <p className="text-rose-300">{String(p.error)}</p>;
    default:
      return <p className="text-zinc-400">{String(p.message ?? "")}</p>;
  }
}

export function Timeline({ steps }: { steps: RunStep[] }) {
  if (steps.length === 0) {
    return <p className="py-6 text-center text-xs text-zinc-500">Waiting for the agent…</p>;
  }
  return (
    <ol className="relative space-y-3 border-l border-zinc-800 pl-5">
      {steps.map((step) => {
        const Icon = ICONS[step.kind] ?? Terminal;
        return (
          <li key={step.seq} className="relative text-xs" data-testid="timeline-step">
            <span className="absolute -left-[27px] top-0.5 flex h-4 w-4 items-center justify-center rounded-full border border-zinc-700 bg-zinc-950">
              <Icon className="h-2.5 w-2.5 text-zinc-400" />
            </span>
            <div className="flex items-baseline gap-2 font-mono text-[10px] uppercase tracking-wider text-zinc-500">
              <span>#{step.seq}</span>
              <span>{step.kind.replace("_", " ")}</span>
              <span className="ml-auto normal-case">{timeOf(step.created_at)}</span>
            </div>
            <div className="mt-0.5 space-y-0.5 break-words">
              <StepBody step={step} />
            </div>
          </li>
        );
      })}
    </ol>
  );
}
