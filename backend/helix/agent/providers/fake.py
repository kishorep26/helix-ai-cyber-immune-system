"""Deterministic fake provider: a rule-based investigator that speaks the tool-call protocol.

It exists so the whole system (loop, persistence, streaming, approvals, evals, UI) runs in tests,
CI and a no-API-key demo. Its "reasoning" is a handful of keyword heuristics over tool output —
it is NOT a language model, and eval numbers produced with it measure the harness, not an LLM.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta
from typing import Any

from helix.agent.providers.base import (
    Conversation,
    LLMProvider,
    LLMTurn,
    ToolCall,
    ToolResult,
    Usage,
)
from helix.agent.tools import SUBMIT_DIAGNOSIS, ToolSpec

_EXCEPTION = re.compile(r"\b\w*(Error|Exception)\b")
_FLAG_HINT = re.compile(r"`([a-z_]+\.[a-z_0-9]+)` with `enabled=(true|false)`")
_HOSTS = {"api.stripe.com": "stripe-api"}
_RUNBOOK_QUERY = {
    "db_connection_exhaustion": "too many clients connection pool exhaustion",
    "disk_full": "no space left on device disk full",
    "memory_leak": "memory leak OOMKilled GC pause",
    "dependency_latency": "upstream timeout third-party dependency latency",
    "bad_deploy": "error spike after release rollback",
    "traffic_spike": "traffic surge saturation scale",
    "no_action_needed": "general incident triage",
    "unknown": "general incident triage",
}


class FakeConversation(Conversation):
    def __init__(self, user: str) -> None:
        self.user = user
        svc = re.search(r"Alerting service: (\S+)", user)
        fired = re.search(r"Alert fired at: (\S+)", user)
        self.alert_service = svc.group(1) if svc else ""
        self.alert_at = datetime.fromisoformat(fired.group(1)) if fired else None
        self.phase = 0
        self.counter = 0
        self.pending: dict[str, tuple[str, dict[str, Any]]] = {}
        self.results: list[tuple[str, dict[str, Any], str, bool]] = []
        self.finding: dict[str, Any] = {}

    def dump(self) -> dict[str, Any]:
        return {
            "user": self.user,
            "phase": self.phase,
            "counter": self.counter,
            "pending": self.pending,
            "results": self.results,
            "finding": self.finding,
        }

    @classmethod
    def load(cls, state: dict[str, Any]) -> FakeConversation:
        conv = cls(state["user"])
        conv.phase = state["phase"]
        conv.counter = state["counter"]
        conv.pending = {k: (v[0], v[1]) for k, v in state["pending"].items()}
        conv.results = [(r[0], r[1], r[2], r[3]) for r in state["results"]]
        conv.finding = state["finding"]
        return conv

    # -- protocol ---------------------------------------------------------------------------
    def _call(self, name: str, args: dict[str, Any]) -> ToolCall:
        self.counter += 1
        call_id = f"fake_{self.counter}"
        self.pending[call_id] = (name, args)
        return ToolCall(call_id, name, args)

    def add_tool_results(self, results: list[ToolResult]) -> None:
        for r in results:
            name, args = self.pending.pop(r.call_id, ("?", {}))
            self.results.append((name, args, r.content, r.is_error))

    def add_user_message(self, text: str) -> None:
        # The fake always submits a diagnosis, so loop nudges never arrive here.
        return None

    def _latest(self, name: str) -> list[tuple[dict[str, Any], Any]]:
        out = []
        for n, args, content, is_error in self.results:
            if n == name and not is_error:
                out.append((args, json.loads(content)))
        return out

    async def next_turn(self) -> LLMTurn:
        self.phase += 1
        if self.phase == 1:
            calls = [self._call("get_service_topology", {})]
            return LLMTurn("Checking topology and current health.", calls, "tool_use", Usage())
        if self.phase == 2:
            return LLMTurn(
                "Gathering logs, deploys and flags.", self._gather(), "tool_use", Usage()
            )
        if self.phase == 3:
            self.finding = self._analyze()
            calls = [
                self._call(
                    "search_runbooks", {"query": _RUNBOOK_QUERY[self.finding["category"]], "k": 4}
                )
            ]
            if self.finding["category"] == "traffic_spike":
                calls.append(
                    self._call(
                        "query_metrics",
                        {
                            "service": self.finding["service"],
                            "metric": "request_rate_rps",
                            "window_minutes": 60,
                        },
                    )
                )
            return LLMTurn(
                f"Hypothesis: {self.finding['category']} on {self.finding['service']}.",
                calls,
                "tool_use",
                Usage(),
            )
        diagnosis = self._diagnosis()
        return LLMTurn(
            "Submitting diagnosis.",
            [self._call(SUBMIT_DIAGNOSIS, diagnosis)],
            "tool_use",
            Usage(),
        )

    # -- heuristics -------------------------------------------------------------------------
    def _gather(self) -> list[ToolCall]:
        topo = self._latest("get_service_topology")[0][1]
        candidates = [self.alert_service] if self.alert_service else []
        for svc in topo["services"]:
            if svc["kind"] != "external" and svc["health"]["status"] != "healthy":
                candidates.append(svc["name"])
        calls = [
            self._call("query_logs", {"service": s, "since_minutes": 180, "limit": 80})
            for s in dict.fromkeys(candidates)
        ][:5]
        calls.append(self._call("get_recent_deploys", {"hours": 24}))
        calls.append(self._call("get_feature_flags", {}))
        return calls

    def _analyze(self) -> dict[str, Any]:
        logs: dict[str, list[str]] = {}
        for args, data in self._latest("query_logs"):
            logs[args["service"]] = [ln for ln in data["lines"] if " INFO " not in ln[8:16]]
        deploys = self._latest("get_recent_deploys")[0][1]["deploys"]
        flags = self._latest("get_feature_flags")[0][1]["flags"]
        topo = {s["name"]: s for s in self._latest("get_service_topology")[0][1]["services"]}

        def find(pattern: str) -> tuple[str, str] | None:
            for svc, lines in logs.items():
                for ln in lines:
                    if pattern.lower() in ln.lower():
                        return svc, ln
            return None

        def recent(ts: str | None, minutes: int) -> bool:
            if ts is None or self.alert_at is None:
                return False
            return datetime.fromisoformat(ts) >= self.alert_at - timedelta(minutes=minutes)

        alerting = topo.get(self.alert_service)
        if alerting is not None and alerting["health"]["status"] == "healthy":
            return {
                "category": "no_action_needed",
                "service": self.alert_service,
                "evidence": [f"{self.alert_service} is healthy again; the alert was transient"],
                "actions": [],
            }
        if hit := find("too many clients") or find("acquire connection"):
            flag = next(
                (
                    f
                    for f in flags
                    if f["enabled"]
                    and f["last_changed_by"] not in (None, "helix-agent")
                    and recent(f["last_changed_at"], 120)
                ),
                None,
            )
            actions = []
            if flag:
                actions.append(
                    {
                        "type": "toggle_feature_flag",
                        "target": flag["flag"],
                        "params": {"enabled": False},
                        "rationale": f"{flag['flag']} was enabled shortly before connections "
                        "climbed to the limit",
                    }
                )
            return {
                "category": "db_connection_exhaustion",
                "service": flag["service"] if flag else "orders-db",
                "evidence": [hit[1]] + ([f"flag {flag['flag']} enabled recently"] if flag else []),
                "actions": actions,
            }
        if hit := find("No space left on device"):
            return self._single("disk_full", hit, "clear_disk")
        if hit := find("OOMKilled") or find("GC pause"):
            return self._single("memory_leak", hit, "restart_service")
        if hit := find("upstream timeout calling"):
            host = re.search(r"calling (\S+)", hit[1])
            target = _HOSTS.get(host.group(1), hit[0]) if host else hit[0]
            return {
                "category": "dependency_latency",
                "service": target,
                "evidence": [hit[1]],
                "actions": [],
            }
        recent_releases = {
            d["service"]: d
            for d in deploys
            if d["kind"] == "release" and recent(d["deployed_at"], 60)
        }
        for svc, lines in logs.items():
            for ln in lines:
                if (
                    " ERROR " in ln[8:16]
                    and svc in recent_releases
                    and _EXCEPTION.search(ln)
                    and "responded" not in ln
                    and "upstream" not in ln
                ):
                    d = recent_releases[svc]
                    return {
                        "category": "bad_deploy",
                        "service": svc,
                        "evidence": [ln, f"{svc} {d['version']} deployed at {d['deployed_at']}"],
                        "actions": [
                            {
                                "type": "rollback_deploy",
                                "target": svc,
                                "params": {},
                                "rationale": f"errors began after {d['version']}",
                            }
                        ],
                    }
        if hit := find("saturated"):
            return {
                "category": "traffic_spike",
                "service": hit[0],
                "evidence": [hit[1]],
                "actions": [],
                "replicas": topo[hit[0]]["replicas"],
            }
        return {"category": "unknown", "service": self.alert_service, "evidence": [], "actions": []}

    @staticmethod
    def _single(category: str, hit: tuple[str, str], action: str) -> dict[str, Any]:
        return {
            "category": category,
            "service": hit[0],
            "evidence": [hit[1]],
            "actions": [
                {
                    "type": action,
                    "target": hit[0],
                    "params": {},
                    "rationale": f"runbook: {category}",
                }
            ],
        }

    def _diagnosis(self) -> dict[str, Any]:
        f = self.finding
        runbooks = self._latest("search_runbooks")
        if f["category"] == "dependency_latency" and runbooks:
            text = " ".join(r["text"] for r in runbooks[0][1]["results"])
            if m := _FLAG_HINT.search(text):
                f["actions"].append(
                    {
                        "type": "toggle_feature_flag",
                        "target": m.group(1),
                        "params": {"enabled": m.group(2) == "true"},
                        "rationale": "runbook mitigation for upstream degradation",
                    }
                )
        if f["category"] == "traffic_spike":
            metrics = self._latest("query_metrics")
            ratio = metrics[0][1]["current"] / metrics[0][1]["baseline"] if metrics else 2.0
            replicas = min(8, max(f["replicas"] + 1, math.ceil(f["replicas"] * ratio)))
            f["actions"].append(
                {
                    "type": "scale_service",
                    "target": f["service"],
                    "params": {"replicas": replicas},
                    "rationale": f"request rate is {ratio:.1f}x baseline",
                }
            )
        if runbooks and runbooks[0][1]["results"]:
            f["evidence"].append(f"runbook: {runbooks[0][1]['results'][0]['title']}")
        known = f["category"] not in ("unknown",)
        return {
            "root_cause_category": f["category"],
            "root_cause_service": f["service"],
            "summary": (
                f"Rule-based diagnosis: {f['category']} on {f['service']}."
                if known
                else "Could not match the evidence to a known failure pattern."
            ),
            "evidence": f["evidence"][:12],
            "confidence": 0.7 if known else 0.2,
            "actions": f["actions"][:4],
        }


class FakeProvider(LLMProvider):
    name = "fake"
    model = "rule-based-v1"

    def start(self, system: str, user: str, tools: list[ToolSpec]) -> Conversation:
        return FakeConversation(user)

    def resume(self, system: str, tools: list[ToolSpec], state: dict[str, Any]) -> Conversation:
        return FakeConversation.load(state)
