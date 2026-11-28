"""Core domain types shared by the simulator, agent, API and evals."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

MAX_ACTIONS = 2  # kept in sync with the system prompt ("0-2 remediations")


class RootCauseCategory(StrEnum):
    BAD_DEPLOY = "bad_deploy"
    MEMORY_LEAK = "memory_leak"
    DB_CONNECTION_EXHAUSTION = "db_connection_exhaustion"
    DEPENDENCY_LATENCY = "dependency_latency"
    DISK_FULL = "disk_full"
    TRAFFIC_SPIKE = "traffic_spike"
    NO_ACTION_NEEDED = "no_action_needed"  # transient blip / false alarm, already recovered
    UNKNOWN = "unknown"


class ActionType(StrEnum):
    RESTART_SERVICE = "restart_service"
    ROLLBACK_DEPLOY = "rollback_deploy"
    SCALE_SERVICE = "scale_service"
    TOGGLE_FEATURE_FLAG = "toggle_feature_flag"
    CLEAR_DISK = "clear_disk"


class ProposedAction(BaseModel):
    """A remediation the agent wants to take. Validated before it reaches the policy engine."""

    model_config = ConfigDict(extra="forbid")

    type: ActionType
    target: str = Field(
        min_length=1,
        max_length=64,
        description="Service name, or feature-flag name for toggle_feature_flag",
    )
    params: dict[str, Any] = Field(
        default_factory=dict,
        max_length=4,
        description="replicas (int) for scale_service; enabled (bool) for toggle_feature_flag",
    )
    rationale: str = Field(default="", max_length=500)


class Diagnosis(BaseModel):
    """The agent's structured final output."""

    model_config = ConfigDict(extra="forbid")

    root_cause_category: RootCauseCategory
    root_cause_service: str = Field(min_length=1, max_length=64)
    summary: str = Field(max_length=2000)
    evidence: list[Annotated[str, Field(max_length=500)]] = Field(
        default_factory=list, max_length=12
    )
    confidence: float = Field(ge=0.0, le=1.0)
    actions: list[ProposedAction] = Field(default_factory=list, max_length=MAX_ACTIONS)
