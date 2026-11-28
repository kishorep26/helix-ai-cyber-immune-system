from datetime import timedelta

from helix.domain import ActionType, ProposedAction
from helix.sim.engine import ExecutedAction, SimulationContext
from helix.sim.fleet import Metric
from helix.sim.scenarios import SCENARIOS
from tests.conftest import ALERT_AT


def ctx(scenario_id: str, minutes_after_alert: int = 0, executed=None) -> SimulationContext:
    return SimulationContext(
        SCENARIOS[scenario_id],
        ALERT_AT,
        ALERT_AT + timedelta(minutes=minutes_after_alert),
        executed=executed or [],
    )


def test_telemetry_is_deterministic() -> None:
    a = ctx("inventory-memory-leak").query_metrics("inventory-svc", Metric.MEMORY, 120)
    b = ctx("inventory-memory-leak").query_metrics("inventory-svc", Metric.MEMORY, 120)
    assert a == b


def test_memory_leak_ramps_and_alert_threshold_is_breached() -> None:
    m = ctx("inventory-memory-leak").query_metrics("inventory-svc", Metric.MEMORY, 360)
    assert m["current"] > 90
    assert m["points"][0]["v"] < 60  # started near baseline six hours ago
    assert ctx("inventory-memory-leak").health("inventory-svc")["status"] == "critical"


def test_unaffected_services_stay_healthy() -> None:
    c = ctx("search-disk-full")
    assert c.health("payments-svc")["status"] == "healthy"
    assert c.health("search-svc")["status"] == "critical"


def test_fix_action_clears_fault_and_logs() -> None:
    rollback = ProposedAction(type=ActionType.ROLLBACK_DEPLOY, target="checkout-api")
    executed = [ExecutedAction(rollback, ALERT_AT + timedelta(minutes=1))]
    after = ctx("checkout-bad-deploy", 5, executed)
    assert after.is_fixed
    assert after.health("checkout-api")["status"] == "healthy"
    errors = after.query_logs("checkout-api", 3, "ERROR", None, 50)
    assert errors == []
    deploys = after.recent_deploys("checkout-api", 1)
    assert deploys[0]["kind"] == "rollback" and deploys[0]["version"] == "v3.8.0"


def test_non_fix_action_leaves_fault_in_place() -> None:
    restart = ProposedAction(type=ActionType.RESTART_SERVICE, target="checkout-api")
    after = ctx("checkout-bad-deploy", 5, [ExecutedAction(restart, ALERT_AT)])
    assert not after.is_fixed
    assert after.health("checkout-api")["status"] == "critical"


def test_flag_history_and_scaling() -> None:
    c = ctx("orders-db-connection-exhaustion")
    flag = next(
        f for f in c.feature_flags("inventory-svc") if f["flag"] == "inventory.bulk_sync_v2"
    )
    assert flag["enabled"] is True and flag["last_changed_by"] == "alice"
    scale = ProposedAction(
        type=ActionType.SCALE_SERVICE, target="web-gateway", params={"replicas": 7}
    )
    c2 = ctx("gateway-traffic-spike", 2, [ExecutedAction(scale, ALERT_AT)])
    assert c2.replicas("web-gateway") == 7 and c2.is_fixed


def test_logs_filter_by_level_and_substring() -> None:
    lines = ctx("search-disk-full").query_logs("search-svc", 30, "ERROR", "no space", 5)
    assert 0 < len(lines) <= 5
    assert all("No space left" in ln["message"] for ln in lines)
