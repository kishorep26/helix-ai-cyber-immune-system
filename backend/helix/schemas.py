"""Pydantic v2 API schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ScenarioOut(BaseModel):
    id: str
    title: str
    description: str
    alert_service: str
    severity: str


class CreateIncidentIn(BaseModel):
    scenario_id: str
    provider: str | None = Field(
        default=None, description="Override the LLM provider: anthropic | openai_compat | fake"
    )


class StartRunIn(BaseModel):
    provider: str | None = Field(
        default=None, description="Override the LLM provider (disabled in public mode)"
    )


class DecisionIn(BaseModel):
    decided_by: str = Field(default="operator", min_length=1, max_length=64)


class RunStepOut(_Out):
    seq: int
    kind: str
    name: str | None
    payload: dict[str, Any]
    created_at: datetime


class RunOut(_Out):
    id: str
    incident_id: str
    provider: str
    model: str
    status: str
    diagnosis: dict[str, Any] | None
    error: str | None
    steps: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    latency_ms: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class RunDetailOut(RunOut):
    trace: list[RunStepOut]


class ActionOut(_Out):
    id: str
    incident_id: str
    run_id: str
    type: str
    target: str
    params: dict[str, Any]
    rationale: str
    risk: str
    policy_reason: str
    status: str
    decided_by: str | None
    decided_at: datetime | None
    executed_at: datetime | None
    result: dict[str, Any] | None
    created_at: datetime


class IncidentOut(_Out):
    id: str
    scenario_id: str
    title: str
    service: str
    severity: str
    status: str
    alert_at: datetime
    created_at: datetime
    resolved_at: datetime | None


class IncidentSummaryOut(IncidentOut):
    latest_run_status: str | None
    pending_approvals: int


class IncidentDetailOut(IncidentOut):
    injected_fault: ScenarioOut
    runs: list[RunOut]
    actions: list[ActionOut]


class ServiceStateOut(BaseModel):
    name: str
    kind: str
    team: str
    replicas: int
    depends_on: list[str]
    status: str
    breaches: list[str]


class FleetOut(BaseModel):
    services: list[ServiceStateOut]
    open_incidents: int
