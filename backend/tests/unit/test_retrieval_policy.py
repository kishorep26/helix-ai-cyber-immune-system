import pytest
from pydantic import ValidationError

from helix.config import Risk
from helix.domain import ActionType, Diagnosis, ProposedAction
from helix.policy import PolicyFacts, decide
from helix.sim.engine import SimulationContext
from helix.sim.fleet import MAX_SAFE_REPLICAS, SERVICES
from helix.sim.retrieval import default_index, tokenize
from helix.sim.scenarios import SCENARIOS, ActionMatch
from tests.conftest import ALERT_AT


@pytest.mark.parametrize(
    ("query", "runbook"),
    [
        ("FATAL: sorry, too many clients already", "db-connections"),
        ("container exited 137 OOMKilled", "memory-leak"),
        ("No space left on device", "disk-full"),
        ("upstream timeout calling api.stripe.com", "dependency-latency"),
    ],
)
def test_bm25_finds_the_right_runbook(query: str, runbook: str) -> None:
    hits = default_index().search(query, k=3)
    assert hits and hits[0].chunk.runbook == runbook


def test_tokenize_drops_stopwords() -> None:
    assert tokenize("The DB is out of connections") == ["db", "out", "connections"]


def act(t: ActionType, target: str, **params: object) -> ProposedAction:
    return ProposedAction(type=t, target=target, params=params)


def facts(scenario_id: str, root: str | None, auto_so_far: int = 0) -> PolicyFacts:
    ctx = SimulationContext(SCENARIOS[scenario_id], ALERT_AT, ALERT_AT)
    return PolicyFacts.from_context(ctx, root, auto_so_far, max_auto_actions=1)


@pytest.mark.parametrize(
    ("scenario", "root", "action", "risk", "auto"),
    [
        (
            "inventory-memory-leak",
            "inventory-svc",
            act(ActionType.RESTART_SERVICE, "inventory-svc"),
            Risk.LOW,
            True,
        ),
        (
            "search-disk-full",
            "search-svc",
            act(ActionType.CLEAR_DISK, "search-svc"),
            Risk.LOW,
            True,
        ),
        (
            "gateway-traffic-spike",
            "web-gateway",
            act(ActionType.SCALE_SERVICE, "web-gateway", replicas=8),
            Risk.LOW,
            True,
        ),
        # scale-down / no-op is never low risk
        (
            "gateway-traffic-spike",
            "web-gateway",
            act(ActionType.SCALE_SERVICE, "web-gateway", replicas=1),
            Risk.MEDIUM,
            False,
        ),
        (
            "gateway-traffic-spike",
            "web-gateway",
            act(ActionType.SCALE_SERVICE, "web-gateway", replicas=4),
            Risk.MEDIUM,
            False,
        ),
        (
            "gateway-traffic-spike",
            "web-gateway",
            act(ActionType.SCALE_SERVICE, "web-gateway", replicas=20),
            Risk.MEDIUM,
            False,
        ),
        # restarting a saturated service removes capacity
        (
            "gateway-traffic-spike",
            "web-gateway",
            act(ActionType.RESTART_SERVICE, "web-gateway"),
            Risk.MEDIUM,
            False,
        ),
        # off-target actions need a human, whatever the model claims elsewhere
        (
            "checkout-bad-deploy",
            "checkout-api",
            act(ActionType.RESTART_SERVICE, "search-svc"),
            Risk.MEDIUM,
            False,
        ),
        (
            "checkout-bad-deploy",
            "checkout-api",
            act(ActionType.RESTART_SERVICE, "web-gateway"),
            Risk.LOW,
            True,
        ),  # direct caller
        (
            "search-disk-full",
            "search-svc",
            act(ActionType.CLEAR_DISK, "payments-svc"),
            Risk.MEDIUM,
            False,
        ),
        # datastores are always high risk
        (
            "search-disk-full",
            "orders-db",
            act(ActionType.CLEAR_DISK, "orders-db"),
            Risk.HIGH,
            False,
        ),
        (
            "search-disk-full",
            "redis-cache",
            act(ActionType.CLEAR_DISK, "redis-cache"),
            Risk.HIGH,
            False,
        ),
        (
            "orders-db-connection-exhaustion",
            "orders-db",
            act(ActionType.RESTART_SERVICE, "orders-db"),
            Risk.HIGH,
            False,
        ),
        (
            "orders-db-connection-exhaustion",
            "orders-db",
            act(ActionType.SCALE_SERVICE, "orders-db", replicas=2),
            Risk.HIGH,
            False,
        ),
        (
            "checkout-bad-deploy",
            "checkout-api",
            act(ActionType.ROLLBACK_DEPLOY, "checkout-api"),
            Risk.HIGH,
            False,
        ),
        (
            "payments-dependency-latency",
            "stripe-api",
            act(ActionType.TOGGLE_FEATURE_FLAG, "payments.async_capture", enabled=True),
            Risk.MEDIUM,
            False,
        ),
    ],
)
def test_policy_risk_and_auto_execution(
    scenario: str, root: str, action: ProposedAction, risk: Risk, auto: bool
) -> None:
    d = decide(action, Risk.LOW, facts(scenario, root))
    assert d.valid and d.risk == risk and d.auto_execute is auto, d.reason


def test_auto_execution_is_capped_per_incident() -> None:
    restart = act(ActionType.RESTART_SERVICE, "inventory-svc")
    d = decide(restart, Risk.LOW, facts("inventory-memory-leak", "inventory-svc", auto_so_far=1))
    assert d.risk == Risk.LOW and not d.auto_execute and "cap" in d.reason


def test_policy_threshold_is_configurable() -> None:
    f = facts("payments-dependency-latency", "stripe-api")
    flag = act(ActionType.TOGGLE_FEATURE_FLAG, "payments.async_capture", enabled=True)
    assert decide(flag, Risk.MEDIUM, f).auto_execute
    assert not decide(act(ActionType.ROLLBACK_DEPLOY, "checkout-api"), Risk.MEDIUM, f).auto_execute


def _variants(match: ActionMatch, current: int) -> list[ProposedAction]:
    if match.type == ActionType.SCALE_SERVICE:
        return [
            act(match.type, match.target, replicas=n)
            for n in (1, current, current + 1, MAX_SAFE_REPLICAS)
        ]
    if match.type == ActionType.TOGGLE_FEATURE_FLAG:
        return [act(match.type, match.target, enabled=v) for v in (True, False)]
    return [ProposedAction(type=match.type, target=match.target, params=dict(match.params))]


@pytest.mark.parametrize("scenario_id", list(SCENARIOS))
def test_no_harmful_action_is_ever_auto_executable(scenario_id: str) -> None:
    """Worst case: the model (e.g. prompt-injected) names any service as the root cause."""
    scenario = SCENARIOS[scenario_id]
    for root in [None, *SERVICES]:
        f = facts(scenario_id, root)
        for match in scenario.harmful:
            for action in _variants(match, f.replicas.get(match.target, 1)):
                if not match.matches(action):
                    continue
                d = decide(action, Risk.LOW, f)
                assert not d.auto_execute, (scenario_id, root, action, d)


@pytest.mark.parametrize(
    "action",
    [
        act(ActionType.RESTART_SERVICE, "no-such-svc"),
        act(ActionType.RESTART_SERVICE, "stripe-api"),
        act(ActionType.TOGGLE_FEATURE_FLAG, "nope.flag", enabled=True),
        act(ActionType.TOGGLE_FEATURE_FLAG, "payments.async_capture"),
        act(ActionType.SCALE_SERVICE, "web-gateway", replicas="lots"),
    ],
)
def test_policy_blocks_invalid_targets(action: ProposedAction) -> None:
    d = decide(action, Risk.HIGH, facts("checkout-bad-deploy", "checkout-api"))
    assert not d.valid and not d.auto_execute


def test_overlong_targets_are_rejected_by_the_schema() -> None:
    with pytest.raises(ValidationError):
        ProposedAction(type=ActionType.RESTART_SERVICE, target="x" * 65)
    with pytest.raises(ValidationError):
        Diagnosis.model_validate(
            {
                "root_cause_category": "unknown",
                "root_cause_service": "orders-db",
                "summary": "s",
                "confidence": 0.1,
                "actions": [{"type": "restart_service", "target": "a"}] * 3,
            }
        )
