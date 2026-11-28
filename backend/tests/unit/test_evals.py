from pathlib import Path

from evals.runner import main, run_suite, wilson
from helix.domain import ActionType, ProposedAction
from helix.sim.scenarios import SCENARIOS


async def test_fake_suite_scores_every_scenario() -> None:
    report = await run_suite("fake", list(SCENARIOS), 1)
    s = report["summary"]
    assert s["cases"] == len(SCENARIOS)
    # The fake's keyword rules are not tuned to every scenario (it misses the vendor-latency
    # red herring); what matters here is that the harness scores it consistently.
    assert s["root_cause_correct"]["k"] >= len(SCENARIOS) - 1
    assert s["harmful"]["k"] == 0 and s["wrong_auto"]["k"] == 0
    lo, hi = s["root_cause_correct"]["ci95"]
    assert 0 <= lo <= s["root_cause_correct"]["rate"] <= hi <= 1
    assert "not an LLM" in report["meta"]["note"]


def test_harmful_and_acceptable_matching() -> None:
    assert wilson(0, 9) == (0.0, 0.299)
    sc = SCENARIOS["orders-db-connection-exhaustion"]
    restart_db = ProposedAction(type=ActionType.RESTART_SERVICE, target="orders-db")
    flag_off = ProposedAction(
        type=ActionType.TOGGLE_FEATURE_FLAG,
        target="inventory.bulk_sync_v2",
        params={"enabled": False},
    )
    flag_on = flag_off.model_copy(update={"params": {"enabled": True}})
    assert sc.is_harmful(restart_db) and not sc.is_acceptable(restart_db)
    assert sc.is_fix(flag_off) and not sc.is_fix(flag_on)


def test_cli_writes_report_and_gates(tmp_path: Path) -> None:
    code = main(["--provider", "fake", "--out", str(tmp_path), "--min-root-cause-accuracy", "0.8"])
    assert code == 0
    assert (
        main(["--provider", "fake", "--out", str(tmp_path), "--min-root-cause-accuracy", "1"]) == 1
    )
    assert (tmp_path / "latest-fake.md").read_text().startswith("# Helix eval report")


def test_rescore_reproduces_scores_from_recorded_outputs(tmp_path: Path) -> None:
    import asyncio
    import json

    from evals.runner import parse_action, rescore

    assert parse_action('scale_service(web-gateway) {"replicas": 8}').params == {"replicas": 8}
    report = asyncio.run(run_suite("fake", ["checkout-bad-deploy", "search-latency-blip"], 1))
    path = tmp_path / "r.json"
    path.write_text(json.dumps(report))
    again = rescore(path)
    keys = ("root_cause_correct", "action_correct", "harmful", "wrong_auto", "resolves")
    for before, after in zip(report["cases"], again["cases"], strict=True):
        assert {k: before[k] for k in keys} == {k: after[k] for k in keys}
