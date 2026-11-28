"""Remediation policy: classify proposed actions by risk and decide what may auto-execute."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from helix.config import Risk
from helix.domain import ActionType, ProposedAction
from helix.sim.engine import SimulationContext
from helix.sim.fleet import FEATURE_FLAGS, MAX_SAFE_REPLICAS, SERVICES, Metric, dependents_of

RISK_ORDER = {Risk.LOW: 0, Risk.MEDIUM: 1, Risk.HIGH: 2}
_STATEFUL_KINDS = {"database", "cache"}
SATURATED_CPU_PCT = 80.0


@dataclass(frozen=True)
class PolicyDecision:
    risk: Risk
    auto_execute: bool
    reason: str
    valid: bool = True


def validate_target(action: ProposedAction) -> str | None:
    """Return an error message if the action targets something that does not exist."""
    if action.type == ActionType.TOGGLE_FEATURE_FLAG:
        if action.target not in FEATURE_FLAGS:
            return f"unknown feature flag '{action.target}'"
        if not isinstance(action.params.get("enabled"), bool):
            return "toggle_feature_flag requires params.enabled (bool)"
        return None
    if action.target not in SERVICES:
        return f"unknown service '{action.target}'"
    if SERVICES[action.target].kind == "external":
        return f"'{action.target}' is an external dependency and cannot be remediated directly"
    if action.type == ActionType.SCALE_SERVICE:
        replicas = action.params.get("replicas")
        if not isinstance(replicas, int) or isinstance(replicas, bool) or replicas < 1:
            return "scale_service requires params.replicas (positive int)"
    return None


@dataclass(frozen=True)
class PolicyFacts:
    """What the policy knows about the fleet and the diagnosis when it judges an action.

    The policy deliberately does not trust the agent: a prompt-injected or confused model can
    claim any root cause, so "low risk" also requires facts the model cannot fake (current
    replica counts, saturation measured from telemetry) and a per-incident auto-execution cap.
    """

    root_cause_service: str | None = None
    replicas: Mapping[str, int] = field(default_factory=dict)
    saturated: frozenset[str] = frozenset()
    unhealthy: frozenset[str] = frozenset()
    auto_executed_so_far: int = 0
    max_auto_actions: int = 1

    @classmethod
    def from_context(
        cls,
        ctx: SimulationContext,
        root_cause_service: str | None,
        auto_executed_so_far: int = 0,
        max_auto_actions: int = 1,
    ) -> PolicyFacts:
        saturated = frozenset(
            name
            for name in SERVICES
            if (ctx.metric_value(name, Metric.CPU, ctx.now_minute) or 0.0) >= SATURATED_CPU_PCT
        )
        unhealthy = frozenset(name for name in SERVICES if ctx.health(name)["status"] != "healthy")
        return cls(
            root_cause_service=root_cause_service,
            replicas={name: ctx.replicas(name) for name in SERVICES},
            saturated=saturated,
            unhealthy=unhealthy,
            auto_executed_so_far=auto_executed_so_far,
            max_auto_actions=max_auto_actions,
        )

    def near_root_cause(self, target: str) -> bool:
        root = self.root_cause_service
        if root is None or root not in SERVICES:
            return False
        return target == root or target in dependents_of(root)


def classify(action: ProposedAction, facts: PolicyFacts) -> tuple[Risk, str]:
    svc = SERVICES.get(action.target)
    stateful = svc is not None and svc.kind in _STATEFUL_KINDS
    near = facts.near_root_cause(action.target)
    if action.type == ActionType.ROLLBACK_DEPLOY:
        return Risk.HIGH, "rollbacks change running code in production"
    if action.type == ActionType.TOGGLE_FEATURE_FLAG:
        return Risk.MEDIUM, "feature flags change user-facing behaviour"
    if stateful:
        return Risk.HIGH, f"{action.type.value} on a stateful datastore affects every caller"
    if action.target not in facts.unhealthy:
        return Risk.MEDIUM, "target is healthy right now; acting on it needs a human"
    if action.type == ActionType.RESTART_SERVICE:
        if action.target in facts.saturated:
            return Risk.MEDIUM, "a rolling restart removes capacity from a saturated service"
        if not near:
            return Risk.MEDIUM, "target is not the diagnosed service or its direct caller"
        return Risk.LOW, "rolling restart of the diagnosed stateless service"
    if action.type == ActionType.SCALE_SERVICE:
        replicas = int(action.params.get("replicas", 0))
        current = facts.replicas.get(action.target, SERVICES[action.target].replicas)
        if replicas <= current:
            return Risk.MEDIUM, f"scale-down or no-op ({current} -> {replicas} replicas)"
        if replicas > MAX_SAFE_REPLICAS:
            return Risk.MEDIUM, f"scaling beyond {MAX_SAFE_REPLICAS} replicas has cost impact"
        if not near:
            return Risk.MEDIUM, "target is not the diagnosed service or its direct caller"
        return Risk.LOW, f"scale-out {current} -> {replicas} within safe bounds"
    if action.type == ActionType.CLEAR_DISK:
        if not near:
            return Risk.MEDIUM, "target is not the diagnosed service or its direct caller"
        return Risk.LOW, "purges rotated logs and temp files on the diagnosed service"
    return Risk.HIGH, "unclassified action"


def decide(
    action: ProposedAction, auto_execute_max_risk: Risk, facts: PolicyFacts
) -> PolicyDecision:
    error = validate_target(action)
    if error is not None:
        return PolicyDecision(Risk.HIGH, False, error, valid=False)
    risk, reason = classify(action, facts)
    auto = RISK_ORDER[risk] <= RISK_ORDER[Risk(auto_execute_max_risk)]
    if auto and facts.auto_executed_so_far >= facts.max_auto_actions:
        auto = False
        reason += f"; auto-execution cap ({facts.max_auto_actions} per incident) reached"
    return PolicyDecision(risk, auto, reason)
