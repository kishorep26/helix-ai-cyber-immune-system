import type {
  Action,
  AppConfig,
  Fleet,
  IncidentDetail,
  IncidentSummary,
  Run,
  Scenario,
  TickResult,
} from "./types";

// Empty string = same origin (the unified Vercel deployment routes /api/* to the backend).
export const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000").replace(
  /\/$/,
  "",
);

// Every state-changing call carries this header. Browsers only send custom headers cross-origin
// after a CORS preflight the API allow-lists, which is what makes it a CSRF defence.
export const CLIENT_HEADER = { "X-Helix-Client": "web" } as const;

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...CLIENT_HEADER, ...init?.headers },
    cache: "no-store",
    credentials: "include", // the public demo scopes incidents with an HttpOnly cookie
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      // non-JSON error body
    }
    throw new ApiError(res.status, detail);
  }
  return (await res.json()) as T;
}

export const api = {
  config: () => request<AppConfig>("/api/config"),
  tick: () => request<TickResult>("/api/tick", { method: "POST" }),
  scenarios: () => request<Scenario[]>("/api/scenarios"),
  fleet: () => request<Fleet>("/api/fleet"),
  incidents: () => request<IncidentSummary[]>("/api/incidents"),
  incident: (id: string) => request<IncidentDetail>(`/api/incidents/${id}`),
  injectFault: (scenarioId: string) =>
    request<IncidentSummary>("/api/incidents", {
      method: "POST",
      body: JSON.stringify({ scenario_id: scenarioId }),
    }),
  reinvestigate: (incidentId: string) =>
    request<Run>(`/api/incidents/${incidentId}/runs`, { method: "POST", body: "{}" }),
  decide: (actionId: string, approve: boolean, decidedBy = "operator") =>
    request<Action>(`/api/actions/${actionId}/${approve ? "approve" : "reject"}`, {
      method: "POST",
      body: JSON.stringify({ decided_by: decidedBy }),
    }),
  runStreamUrl: (runId: string) => `${API_URL}/api/runs/${runId}/stream`,
  eventsUrl: () => `${API_URL}/api/events`,
};
