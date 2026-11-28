import pytest

from helix.config import Risk
from helix.domain import ActionType, ProposedAction
from helix.policy import decide
from helix.sim.retrieval import default_index, tokenize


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


@pytest.mark.parametrize(
    ("action", "risk", "auto"),
    [
        (act(ActionType.RESTART_SERVICE, "inventory-svc"), Risk.LOW, True),
        (act(ActionType.RESTART_SERVICE, "orders-db"), Risk.HIGH, False),
        (act(ActionType.ROLLBACK_DEPLOY, "checkout-api"), Risk.HIGH, False),
        (act(ActionType.SCALE_SERVICE, "web-gateway", replicas=8), Risk.LOW, True),
        (act(ActionType.SCALE_SERVICE, "web-gateway", replicas=20), Risk.MEDIUM, False),
        (
            act(ActionType.TOGGLE_FEATURE_FLAG, "payments.async_capture", enabled=True),
            Risk.MEDIUM,
            False,
        ),
        (act(ActionType.CLEAR_DISK, "search-svc"), Risk.LOW, True),
        (act(ActionType.SCALE_SERVICE, "orders-db", replicas=2), Risk.HIGH, False),
    ],
)
def test_policy_risk_and_auto_execution(action: ProposedAction, risk: Risk, auto: bool) -> None:
    d = decide(action, Risk.LOW)
    assert d.valid and d.risk == risk and d.auto_execute is auto


def test_policy_threshold_is_configurable() -> None:
    flag = act(ActionType.TOGGLE_FEATURE_FLAG, "payments.async_capture", enabled=True)
    assert decide(flag, Risk.MEDIUM).auto_execute
    assert not decide(act(ActionType.ROLLBACK_DEPLOY, "checkout-api"), Risk.MEDIUM).auto_execute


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
    d = decide(action, Risk.HIGH)
    assert not d.valid and not d.auto_execute
