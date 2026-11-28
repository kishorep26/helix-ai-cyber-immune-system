import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ActionCard } from "@/components/ActionCard";
import { FleetTopology } from "@/components/FleetTopology";
import { Timeline } from "@/components/Timeline";
import type { Action, RunStep, ServiceState } from "@/lib/types";

const action: Action = {
  id: "a1",
  incident_id: "i1",
  run_id: "r1",
  type: "rollback_deploy",
  target: "checkout-api",
  params: {},
  rationale: "errors began after v3.8.1",
  risk: "high",
  policy_reason: "rollbacks change running code in production",
  status: "pending_approval",
  decided_by: null,
  decided_at: null,
  executed_at: null,
  result: null,
  created_at: "2026-01-15T14:00:00Z",
};

describe("ActionCard", () => {
  it("approves a pending risky action", async () => {
    const onDecide = vi.fn().mockResolvedValue(undefined);
    render(<ActionCard action={action} onDecide={onDecide} />);
    await userEvent.click(screen.getByRole("button", { name: /approve/i }));
    expect(onDecide).toHaveBeenCalledWith("a1", true);
  });

  it("shows the API error when a decision fails", async () => {
    const onDecide = vi.fn().mockRejectedValue(new Error("action is executed, not pending_approval"));
    render(<ActionCard action={action} onDecide={onDecide} />);
    await userEvent.click(screen.getByRole("button", { name: /reject/i }));
    expect(await screen.findByText(/not pending_approval/)).toBeInTheDocument();
  });

  it("hides approval buttons once decided", () => {
    render(<ActionCard action={{ ...action, status: "executed" }} onDecide={vi.fn()} />);
    expect(screen.queryByRole("button", { name: /approve/i })).not.toBeInTheDocument();
  });
});

describe("Timeline", () => {
  it("renders tool calls, diagnosis and policy steps", () => {
    const steps: RunStep[] = [
      {
        run_id: "r1",
        seq: 1,
        kind: "tool_call",
        name: "query_logs",
        payload: { arguments: { service: "checkout-api" }, result: "KeyError: 'currency'", is_error: false },
        created_at: "2026-01-15T14:00:00Z",
      },
      {
        run_id: "r1",
        seq: 2,
        kind: "diagnosis",
        name: null,
        payload: { root_cause_category: "bad_deploy", root_cause_service: "checkout-api", confidence: 0.82 },
        created_at: "2026-01-15T14:00:01Z",
      },
      {
        run_id: "r1",
        seq: 3,
        kind: "policy",
        name: "rollback_deploy",
        payload: { type: "rollback_deploy", target: "checkout-api", risk: "high", decision: "pending_approval", reason: "r" },
        created_at: "2026-01-15T14:00:01Z",
      },
    ];
    render(<Timeline steps={steps} />);
    expect(screen.getAllByTestId("timeline-step")).toHaveLength(3);
    expect(screen.getByText("query_logs(service=checkout-api)")).toBeInTheDocument();
    expect(screen.getByText(/82%/)).toBeInTheDocument();
    expect(screen.getByText(/pending approval/)).toBeInTheDocument();
  });
});

describe("FleetTopology", () => {
  it("colors nodes by health", () => {
    const services: ServiceState[] = [
      { name: "web-gateway", kind: "service", team: "edge", replicas: 4, depends_on: ["checkout-api"], status: "healthy", breaches: [] },
      { name: "checkout-api", kind: "service", team: "commerce", replicas: 3, depends_on: [], status: "critical", breaches: ["error_rate_pct=18"] },
    ];
    render(<FleetTopology services={services} />);
    expect(screen.getByTestId("node-checkout-api")).toHaveAttribute("data-status", "critical");
    expect(screen.getByTestId("node-web-gateway")).toHaveAttribute("data-status", "healthy");
  });
});
