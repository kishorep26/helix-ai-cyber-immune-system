"""Deterministic telemetry engine.

Given a scenario, the moment its alert fired, the current time, and the remediations executed so
far, it answers the questions an on-call engineer asks: what do the metrics look like, what's in
the logs, what deployed recently, which flags changed. Everything is a pure function of its
inputs (noise is hash-seeded), so investigations are reproducible and evals are stable.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from helix.domain import ActionType, ProposedAction
from helix.sim.fleet import (
    DB_MAX_CONNECTIONS,
    FEATURE_FLAGS,
    HEALTH_THRESHOLDS,
    SERVICES,
    Metric,
    dependents_of,
)
from helix.sim.scenarios import (
    BACKGROUND_DEPLOYS,
    BACKGROUND_LOGS,
    Deploy,
    LogTemplate,
    Scenario,
)

_REQUEST_PATHS = {
    "web-gateway": "GET /",
    "checkout-api": "POST /v1/orders",
    "payments-svc": "POST /v1/charges",
    "inventory-svc": "GET /v1/skus/{id}",
    "search-svc": "GET /v1/search",
    "orders-db": None,
    "redis-cache": None,
    "stripe-api": None,
}


@dataclass(frozen=True)
class ExecutedAction:
    action: ProposedAction
    executed_at: datetime


def _minute(ts: datetime) -> int:
    return int(ts.timestamp() // 60)


def _from_minute(minute: int) -> datetime:
    return datetime.fromtimestamp(minute * 60, tz=UTC)


def _noise(seed: int, *parts: object) -> float:
    """Deterministic pseudo-random value in [-1, 1]."""
    digest = hashlib.blake2b(repr((seed, *parts)).encode(), digest_size=8).digest()
    return (int.from_bytes(digest, "big") / 2**64) * 2 - 1


@dataclass
class SimulationContext:
    scenario: Scenario
    alert_at: datetime
    now: datetime
    seed: int = 7
    executed: list[ExecutedAction] = field(default_factory=list)

    # ---- derived timing -------------------------------------------------------------------
    @property
    def alert_minute(self) -> int:
        return _minute(self.alert_at)

    @property
    def now_minute(self) -> int:
        return max(_minute(self.now), self.alert_minute)

    @property
    def onset_minute(self) -> int:
        return self.alert_minute - self.scenario.onset_minutes_before_alert

    @property
    def fixed_minute(self) -> int | None:
        fixes = [_minute(e.executed_at) for e in self.executed if self.scenario.is_fix(e.action)]
        return min(fixes) if fixes else None

    @property
    def is_fixed(self) -> bool:
        fixed = self.fixed_minute
        return fixed is not None and fixed <= self.now_minute

    def _active(self, minute: int, starts_at: int, ends_at: int | None = None) -> bool:
        if minute < self.onset_minute + starts_at:
            return False
        if ends_at is not None and minute >= self.onset_minute + ends_at:
            return False  # self-resolving effect (e.g. a transient blip)
        fixed = self.fixed_minute
        return not (fixed is not None and minute >= fixed)

    # ---- metrics --------------------------------------------------------------------------
    def metric_value(self, service: str, metric: Metric, minute: int) -> float | None:
        svc = SERVICES[service]
        base = svc.baselines.get(metric)
        if base is None:
            return None
        value = base * (1 + 0.04 * _noise(self.seed, service, metric, minute))
        caps: list[float] = []
        for eff in self.scenario.effects:
            if eff.service != service or eff.metric != metric:
                continue
            if not self._active(minute, eff.starts_at, eff.ends_at):
                continue
            if eff.kind == "step":
                value += eff.magnitude
            else:
                elapsed = minute - (self.onset_minute + eff.starts_at)
                value += eff.magnitude * elapsed
            if eff.cap is not None:
                caps.append(eff.cap)
        if caps:
            value = min(value, max(caps))
        if metric in (Metric.CPU, Metric.MEMORY, Metric.DISK, Metric.ERROR_RATE):
            value = min(value, 100.0)
        if metric == Metric.DB_CONNECTIONS:
            value = min(value, float(DB_MAX_CONNECTIONS))
        return round(max(value, 0.0), 2)

    def query_metrics(self, service: str, metric: Metric, window_minutes: int) -> dict[str, Any]:
        if service not in SERVICES:
            raise ValueError(f"unknown service '{service}'")
        if SERVICES[service].baselines.get(metric) is None:
            available = [m.value for m in SERVICES[service].baselines]
            raise ValueError(f"{service} does not report {metric.value}; available: {available}")
        end = self.now_minute
        start = end - window_minutes
        step = max(1, window_minutes // 24)
        points = [
            {"t": _from_minute(m).isoformat(), "v": self.metric_value(service, metric, m)}
            for m in range(start, end + 1, step)
        ]
        values = [float(p["v"]) for p in points if p["v"] is not None]  # type: ignore[arg-type]
        baseline = SERVICES[service].baselines[metric]
        current = values[-1]
        return {
            "service": service,
            "metric": metric.value,
            "window_minutes": window_minutes,
            "step_minutes": step,
            "baseline": baseline,
            "current": current,
            "min": min(values),
            "max": max(values),
            "change_vs_baseline_pct": round((current - baseline) / baseline * 100, 1),
            "points": points,
        }

    def health(self, service: str) -> dict[str, Any]:
        status = "healthy"
        breaches: list[str] = []
        for metric, (warn, crit) in HEALTH_THRESHOLDS.items():
            value = self.metric_value(service, metric, self.now_minute)
            if value is None:
                continue
            if value >= crit:
                status = "critical"
                breaches.append(f"{metric.value}={value}")
            elif value >= warn:
                if status != "critical":
                    status = "degraded"
                breaches.append(f"{metric.value}={value}")
        return {"status": status, "breaches": breaches}

    # ---- topology -------------------------------------------------------------------------
    def replicas(self, service: str) -> int:
        replicas = SERVICES[service].replicas
        for e in self.executed:
            if e.action.type == ActionType.SCALE_SERVICE and e.action.target == service:
                replicas = int(e.action.params.get("replicas", replicas))
        return replicas

    def topology(self) -> dict[str, Any]:
        return {
            "services": [
                {
                    "name": s.name,
                    "kind": s.kind,
                    "team": s.team,
                    "replicas": self.replicas(s.name),
                    "depends_on": list(s.depends_on),
                    "dependents": dependents_of(s.name),
                    "health": self.health(s.name),
                }
                for s in SERVICES.values()
            ]
        }

    # ---- deploys --------------------------------------------------------------------------
    def _all_deploys(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        deploys: tuple[Deploy, ...] = (*BACKGROUND_DEPLOYS, *self.scenario.deploys)
        for d in deploys:
            at = self.alert_at - timedelta(minutes=d.minutes_before_alert)
            out.append(
                {
                    "service": d.service,
                    "version": d.version,
                    "previous_version": d.previous_version,
                    "deployed_at": at,
                    "author": d.author,
                    "summary": d.summary,
                    "kind": "release",
                }
            )
        for e in self.executed:
            if e.action.type != ActionType.ROLLBACK_DEPLOY or e.executed_at > self.now:
                continue
            current = self._current_version(out, e.action.target, e.executed_at)
            if current is None:
                continue
            out.append(
                {
                    "service": e.action.target,
                    "version": current["previous_version"],
                    "previous_version": current["version"],
                    "deployed_at": e.executed_at,
                    "author": "helix-agent",
                    "summary": f"Rollback of {current['version']}",
                    "kind": "rollback",
                }
            )
        return [d for d in out if d["deployed_at"] <= max(self.now, self.alert_at)]

    @staticmethod
    def _current_version(
        deploys: list[dict[str, Any]], service: str, before: datetime
    ) -> dict[str, Any] | None:
        mine = [d for d in deploys if d["service"] == service and d["deployed_at"] <= before]
        return max(mine, key=lambda d: d["deployed_at"]) if mine else None

    def recent_deploys(self, service: str | None, hours: int) -> list[dict[str, Any]]:
        cutoff = max(self.now, self.alert_at) - timedelta(hours=hours)
        deploys = [
            d
            for d in self._all_deploys()
            if d["deployed_at"] >= cutoff and (service is None or d["service"] == service)
        ]
        deploys.sort(key=lambda d: d["deployed_at"], reverse=True)
        return [{**d, "deployed_at": d["deployed_at"].isoformat()} for d in deploys]

    # ---- feature flags --------------------------------------------------------------------
    def feature_flags(self, service: str | None) -> list[dict[str, Any]]:
        flags: list[dict[str, Any]] = []
        for name, (owner, default) in FEATURE_FLAGS.items():
            if service is not None and owner != service:
                continue
            history: list[dict[str, Any]] = []
            for fc in self.scenario.flag_changes:
                if fc.flag == name:
                    at = self.alert_at - timedelta(minutes=fc.minutes_before_alert)
                    history.append({"enabled": fc.enabled, "at": at, "by": fc.changed_by})
            for e in self.executed:
                if e.action.type == ActionType.TOGGLE_FEATURE_FLAG and e.action.target == name:
                    history.append(
                        {
                            "enabled": bool(e.action.params.get("enabled")),
                            "at": e.executed_at,
                            "by": "helix-agent",
                        }
                    )
            history = [h for h in history if h["at"] <= max(self.now, self.alert_at)]
            history.sort(key=lambda h: h["at"])
            enabled = history[-1]["enabled"] if history else default
            flags.append(
                {
                    "flag": name,
                    "service": owner,
                    "enabled": enabled,
                    "last_changed_at": history[-1]["at"].isoformat() if history else None,
                    "last_changed_by": history[-1]["by"] if history else None,
                }
            )
        return flags

    # ---- logs -----------------------------------------------------------------------------
    def _templates(self) -> list[tuple[LogTemplate, bool]]:
        """(template, is_fault_log). Fault logs stop once the fault is fixed."""
        return [(t, False) for t in BACKGROUND_LOGS] + [(t, True) for t in self.scenario.logs]

    def query_logs(
        self,
        service: str,
        since_minutes: int,
        level: str | None,
        contains: str | None,
        limit: int,
    ) -> list[dict[str, Any]]:
        if service not in SERVICES:
            raise ValueError(f"unknown service '{service}'")
        end = self.now_minute
        start = end - since_minutes
        lines: list[dict[str, Any]] = []
        path = _REQUEST_PATHS.get(service)
        for minute in range(start, end + 1):
            ts = _from_minute(minute)
            if path is not None:
                ms = int(40 + 30 * abs(_noise(self.seed, service, "lat", minute)))
                lines.append(_line(ts, service, "INFO", f"{path} 200 in {ms}ms"))
            for tpl, is_fault in self._templates():
                if tpl.service != service:
                    continue
                if is_fault:
                    if not self._active(minute, tpl.starts_at, tpl.ends_at):
                        continue
                    offset = minute - (self.onset_minute + tpl.starts_at)
                else:
                    offset = minute
                if offset % tpl.every_minutes == 0:
                    lines.append(_line(ts + timedelta(seconds=17), service, tpl.level, tpl.message))
        for e in self.executed:
            if e.action.target == service and _minute(e.executed_at) >= start:
                msg = f"helix remediation applied: {e.action.type.value} {e.action.params or ''}"
                lines.append(_line(e.executed_at, service, "INFO", msg.strip()))
        if level:
            lines = [ln for ln in lines if ln["level"] == level.upper()]
        if contains:
            needle = contains.lower()
            lines = [ln for ln in lines if needle in ln["message"].lower()]
        lines.sort(key=lambda ln: ln["ts"], reverse=True)
        return lines[:limit]


def _line(ts: datetime, service: str, level: str, message: str) -> dict[str, Any]:
    return {"ts": ts.isoformat(), "service": service, "level": level, "message": message}
