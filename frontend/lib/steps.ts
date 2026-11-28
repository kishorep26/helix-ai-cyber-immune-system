import type { RunStep } from "./types";

/** Merge newly streamed steps into the list: de-duplicated by seq, kept in seq order. */
export function mergeSteps(current: RunStep[], incoming: RunStep[]): RunStep[] {
  if (incoming.length === 0) return current;
  const bySeq = new Map(current.map((s) => [s.seq, s]));
  for (const step of incoming) bySeq.set(step.seq, step);
  return [...bySeq.values()].sort((a, b) => a.seq - b.seq);
}

export function formatArgs(args: unknown): string {
  if (!args || typeof args !== "object") return "";
  return Object.entries(args as Record<string, unknown>)
    .filter(([, v]) => v !== null && v !== undefined)
    .map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`)
    .join(", ");
}

export function summarizeResult(result: unknown, max = 220): string {
  if (typeof result !== "string") return "";
  const text = result.replace(/\s+/g, " ");
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

export function timeOf(iso: string): string {
  return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}
