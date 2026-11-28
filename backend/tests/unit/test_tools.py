import json

from helix.agent.tools import TOOLS, execute_tool
from helix.domain import Diagnosis
from helix.sim.engine import SimulationContext
from helix.sim.scenarios import SCENARIOS
from tests.conftest import ALERT_AT

CTX = SimulationContext(SCENARIOS["checkout-bad-deploy"], ALERT_AT, ALERT_AT)


def test_schemas_are_self_contained() -> None:
    for spec in TOOLS.values():
        schema = json.dumps(spec.json_schema())
        assert "$ref" not in schema and '"title"' not in schema
        assert spec.json_schema()["type"] == "object"


def test_invalid_arguments_become_tool_errors() -> None:
    out = execute_tool(CTX, "query_metrics", {"service": "checkout-api", "metric": "vibes"})
    assert out.is_error and "metric" in out.content
    out = execute_tool(CTX, "query_logs", {"service": "checkout-api", "limit": 5000})
    assert out.is_error and "limit" in out.content
    out = execute_tool(CTX, "query_logs", {"service": "checkout-api", "surprise": 1})
    assert out.is_error


def test_unknown_service_and_tool() -> None:
    assert execute_tool(CTX, "query_logs", {"service": "mainframe"}).is_error
    assert execute_tool(CTX, "rm_rf", {}).is_error


def test_metrics_tool_returns_compact_series() -> None:
    out = execute_tool(
        CTX, "query_metrics", {"service": "checkout-api", "metric": "error_rate_pct"}
    )
    data = json.loads(out.content)
    assert not out.is_error and "series" in data and "points" not in data
    assert data["current"] > 5


def test_submit_diagnosis_is_validated_not_executed() -> None:
    bad = execute_tool(CTX, "submit_diagnosis", {"root_cause_category": "gremlins"})
    assert bad.is_error
    good = execute_tool(
        CTX,
        "submit_diagnosis",
        {
            "root_cause_category": "bad_deploy",
            "root_cause_service": "checkout-api",
            "summary": "s",
            "confidence": 0.9,
            "actions": [{"type": "rollback_deploy", "target": "checkout-api"}],
        },
    )
    assert not good.is_error and isinstance(good.data, Diagnosis)
