"""Remediation policy: classify proposed actions by risk and decide what may auto-execute."""

from __future__ import annotations

from dataclasses import dataclass

from helix.config import Risk
from helix.domain import ActionType, ProposedAction
from helix.sim.fleet import FEATURE_FLAGS, MAX_SAFE_REPLICAS, SERVICES

RISK_ORDER = {Risk.LOW: 0, Risk.MEDIUM: 1, Risk.HIGH: 2}
_STATEFUL_KINDS = {"database", "cache"}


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


def classify(action: ProposedAction) -> tuple[Risk, str]:
    svc = SERVICES.get(action.target)
    if action.type == ActionType.ROLLBACK_DEPLOY:
        return Risk.HIGH, "rollbacks change running code in production"
    if action.type == ActionType.RESTART_SERVICE:
        if svc is not None and svc.kind in _STATEFUL_KINDS:
            return Risk.HIGH, "restarting a stateful datastore drops in-flight work fleet-wide"
        return Risk.LOW, "rolling restart of a stateless service"
    if action.type == ActionType.SCALE_SERVICE:
        if svc is not None and svc.kind in _STATEFUL_KINDS:
            return Risk.HIGH, "scaling a stateful datastore is not a routine operation"
        replicas = int(action.params.get("replicas", 0))
        if replicas > MAX_SAFE_REPLICAS:
            return Risk.MEDIUM, f"scaling beyond {MAX_SAFE_REPLICAS} replicas has cost impact"
        return Risk.LOW, "horizontal scale-out within safe bounds"
    if action.type == ActionType.TOGGLE_FEATURE_FLAG:
        return Risk.MEDIUM, "feature flags change user-facing behaviour"
    if action.type == ActionType.CLEAR_DISK:
        return Risk.LOW, "purges rotated logs and temp files only"
    return Risk.HIGH, "unclassified action"


def decide(action: ProposedAction, auto_execute_max_risk: Risk) -> PolicyDecision:
    error = validate_target(action)
    if error is not None:
        return PolicyDecision(Risk.HIGH, False, error, valid=False)
    risk, reason = classify(action)
    auto = RISK_ORDER[risk] <= RISK_ORDER[Risk(auto_execute_max_risk)]
    return PolicyDecision(risk, auto, reason)
