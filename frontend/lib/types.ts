export type IncidentStatus =
  | "investigating"
  | "awaiting_approval"
  | "resolved"
  | "unresolved"
  | "failed";

export type RunStatus = "queued" | "running" | "completed" | "failed" | "budget_exceeded";

export interface Scenario {
  id: string;
  title: string;
  description: string;
  alert_service: string;
  severity: string;
}

export interface Incident {
  id: string;
  scenario_id: string;
  title: string;
  service: string;
  severity: string;
  status: IncidentStatus;
  alert_at: string;
  created_at: string;
  resolved_at: string | null;
}

export interface IncidentSummary extends Incident {
  latest_run_status: RunStatus | null;
  pending_approvals: number;
}

export interface ProposedAction {
  type: string;
  target: string;
  params: Record<string, unknown>;
  rationale: string;
}

export interface Diagnosis {
  root_cause_category: string;
  root_cause_service: string;
  summary: string;
  evidence: string[];
  confidence: number;
  actions: ProposedAction[];
}

export interface Run {
  id: string;
  incident_id: string;
  provider: string;
  model: string;
  status: RunStatus;
  diagnosis: Diagnosis | null;
  error: string | null;
  steps: number;
  tool_calls: number;
  input_tokens: number;
  output_tokens: number;
  latency_ms: number;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export type ActionStatus =
  | "pending_approval"
  | "queued"
  | "executing"
  | "executed"
  | "rejected"
  | "blocked"
  | "failed";

export interface Action {
  id: string;
  incident_id: string;
  run_id: string;
  type: string;
  target: string;
  params: Record<string, unknown>;
  rationale: string;
  risk: "low" | "medium" | "high";
  policy_reason: string;
  status: ActionStatus;
  decided_by: string | null;
  decided_at: string | null;
  executed_at: string | null;
  result: Record<string, unknown> | null;
  created_at: string;
}

export interface IncidentDetail extends Incident {
  injected_fault: Scenario;
  runs: Run[];
  actions: Action[];
}

export type StepKind =
  | "llm_turn"
  | "tool_call"
  | "retry"
  | "nudge"
  | "diagnosis"
  | "error"
  | "policy"
  | "action"
  | "note";

export interface RunStep {
  run_id: string;
  seq: number;
  kind: StepKind;
  name: string | null;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface ServiceState {
  name: string;
  kind: "service" | "database" | "cache" | "external";
  team: string;
  replicas: number;
  depends_on: string[];
  status: "healthy" | "degraded" | "critical";
  breaches: string[];
}

export interface Fleet {
  services: ServiceState[];
  open_incidents: number;
}

export interface AppConfig {
  mode: "worker" | "serverless";
  public: boolean;
  provider: string;
  limits: { incidents_per_hour: number; runs_per_incident: number; open_incidents: number } | null;
}

export interface TickResult {
  mode?: string;
  processed: string[];
  more: boolean;
}
