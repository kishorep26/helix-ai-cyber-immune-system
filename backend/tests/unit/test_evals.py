from pathlib import Path

from evals.runner import main, run_suite
from helix.domain import ActionType, ProposedAction
from helix.sim.scenarios import SCENARIOS


async def test_fake_suite_scores_every_scenario() -> None:
    report = await run_suite("fake", list(SCENARIOS), 1)
    s = report["summary"]
    assert s["cases"] == len(SCENARIOS)
    assert s["root_cause_accuracy"] == 1.0 and s["harmful_action_rate"] == 0.0
    assert "not an LLM" in report["meta"]["note"]


def test_harmful_and_acceptable_matching() -> None:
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
    code = main(["--provider", "fake", "--out", str(tmp_path), "--min-root-cause-accuracy", "1"])
    assert code == 0
    assert (tmp_path / "latest-fake.md").read_text().startswith("# Helix eval report")
