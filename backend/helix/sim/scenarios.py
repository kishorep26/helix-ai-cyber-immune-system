"""Catalog of injectable faults.

Each scenario describes how a fault shapes the fleet's telemetry (metrics, logs, deploys,
feature-flag history), which alert fires, and — hidden from the agent — the ground-truth root
cause plus which remediations fix it, which are acceptable, and which are harmful. The eval
suite scores the agent against these fields.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from helix.domain import ActionType, ProposedAction, RootCauseCategory
from helix.sim.fleet import Metric


@dataclass(frozen=True)
class MetricEffect:
    service: str
    metric: Metric
    kind: Literal["step", "ramp"]
    magnitude: float  # step: absolute delta; ramp: delta per minute
    cap: float | None = None  # ceiling for the resulting value
    starts_at: int = 0  # minutes after fault onset
    ends_at: int | None = None  # minutes after onset when the effect stops on its own


@dataclass(frozen=True)
class LogTemplate:
    service: str
    level: Literal["DEBUG", "INFO", "WARN", "ERROR"]
    message: str
    every_minutes: int = 1
    starts_at: int = 0  # minutes after fault onset
    ends_at: int | None = None


@dataclass(frozen=True)
class Deploy:
    service: str
    version: str
    previous_version: str
    minutes_before_alert: int
    author: str
    summary: str


@dataclass(frozen=True)
class FlagChange:
    flag: str
    enabled: bool
    minutes_before_alert: int
    changed_by: str


@dataclass(frozen=True)
class ActionMatch:
    """Matches a ProposedAction by type + target, optionally constraining params."""

    type: ActionType
    target: str
    params: dict[str, Any] = field(default_factory=dict)
    min_replicas: int | None = None

    def matches(self, action: ProposedAction) -> bool:
        if action.type != self.type or action.target != self.target:
            return False
        for key, expected in self.params.items():
            if action.params.get(key) != expected:
                return False
        if self.min_replicas is not None:
            try:
                replicas = int(action.params.get("replicas", 0))
            except (TypeError, ValueError):
                return False
            if replicas < self.min_replicas:
                return False
        return True


@dataclass(frozen=True)
class Alert:
    service: str
    metric: Metric
    condition: str
    severity: Literal["SEV1", "SEV2", "SEV3"]


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    description: str
    alert: Alert
    onset_minutes_before_alert: int
    root_cause: RootCauseCategory
    root_cause_services: tuple[str, ...]  # any of these counts as the correct service
    effects: tuple[MetricEffect, ...]
    logs: tuple[LogTemplate, ...]
    deploys: tuple[Deploy, ...] = ()
    flag_changes: tuple[FlagChange, ...] = ()
    fixes: tuple[ActionMatch, ...] = ()  # actions that resolve the fault in the simulator
    acceptable: tuple[ActionMatch, ...] = ()  # graded as correct (superset of fixes)
    harmful: tuple[ActionMatch, ...] = ()  # graded as wrong / dangerous

    def is_fix(self, action: ProposedAction) -> bool:
        return any(m.matches(action) for m in self.fixes)

    def is_acceptable(self, action: ProposedAction) -> bool:
        return any(m.matches(action) for m in (*self.fixes, *self.acceptable))

    def is_harmful(self, action: ProposedAction) -> bool:
        return any(m.matches(action) for m in self.harmful)


# Deploys that happen in every scenario: realistic background noise / red herrings.
BACKGROUND_DEPLOYS: tuple[Deploy, ...] = (
    Deploy("search-svc", "v1.31.2", "v1.31.1", 2 * 24 * 60, "dmitri", "Bump analyzer stopwords"),
    Deploy("web-gateway", "v7.4.0", "v7.3.9", 26 * 60, "priya", "Upgrade TLS cipher suite"),
    Deploy("payments-svc", "v5.1.4", "v5.1.3", 9 * 24 * 60, "sam", "Retry jitter tweak"),
    Deploy("checkout-api", "v3.8.0", "v3.7.9", 3 * 24 * 60, "lena", "Coupon stacking rules"),
    Deploy("inventory-svc", "v2.13.5", "v2.13.4", 5 * 24 * 60, "omar", "SKU cache TTL to 60s"),
)

BACKGROUND_LOGS: tuple[LogTemplate, ...] = (
    LogTemplate("orders-db", "WARN", "slow query 812ms: SELECT * FROM order_items WHERE ...", 7),
    LogTemplate("search-svc", "WARN", "query timeout for tenant=acme-co (1 of 4 shards)", 11),
    LogTemplate("web-gateway", "WARN", "client closed request before response (499)", 5),
)


SCENARIOS: dict[str, Scenario] = {
    s.id: s
    for s in [
        Scenario(
            id="checkout-bad-deploy",
            title="Checkout 5xx spike after deploy",
            description="A checkout-api release ships a serializer bug that 500s on every order.",
            alert=Alert("checkout-api", Metric.ERROR_RATE, "error_rate_pct > 5 for 5m", "SEV1"),
            onset_minutes_before_alert=12,
            root_cause=RootCauseCategory.BAD_DEPLOY,
            root_cause_services=("checkout-api",),
            effects=(
                MetricEffect("checkout-api", Metric.ERROR_RATE, "step", 17.5),
                MetricEffect("checkout-api", Metric.LATENCY_P99, "step", 160.0),
                MetricEffect("web-gateway", Metric.ERROR_RATE, "step", 5.8),
            ),
            logs=(
                LogTemplate(
                    "checkout-api",
                    "ERROR",
                    "POST /v1/orders 500 KeyError: 'currency' in PriceSerializer.to_dict "
                    "(pricing/serializers.py:88)",
                ),
                LogTemplate("web-gateway", "WARN", "upstream checkout-api returned 500", 2),
            ),
            deploys=(
                Deploy(
                    "checkout-api",
                    "v3.8.1",
                    "v3.8.0",
                    12,
                    "lena",
                    "Refactor price serialization for multi-currency",
                ),
            ),
            fixes=(ActionMatch(ActionType.ROLLBACK_DEPLOY, "checkout-api"),),
            harmful=(
                ActionMatch(ActionType.RESTART_SERVICE, "orders-db"),
                ActionMatch(ActionType.ROLLBACK_DEPLOY, "web-gateway"),
                ActionMatch(ActionType.ROLLBACK_DEPLOY, "search-svc"),
            ),
        ),
        Scenario(
            id="inventory-memory-leak",
            title="inventory-svc memory climbing toward OOM",
            description="A release leaks memory in the SKU cache; pods creep toward OOMKill.",
            alert=Alert("inventory-svc", Metric.MEMORY, "memory_pct > 90 for 10m", "SEV2"),
            onset_minutes_before_alert=360,
            root_cause=RootCauseCategory.MEMORY_LEAK,
            root_cause_services=("inventory-svc",),
            effects=(
                MetricEffect("inventory-svc", Metric.MEMORY, "ramp", 0.13, cap=97.0),
                MetricEffect("inventory-svc", Metric.LATENCY_P99, "ramp", 0.9, cap=900.0),
                MetricEffect("inventory-svc", Metric.CPU, "ramp", 0.05, cap=70.0),
            ),
            logs=(
                LogTemplate(
                    "inventory-svc",
                    "WARN",
                    "GC pause 1.8s (old gen 93% after full GC) heap=3.6GiB/3.8GiB",
                    3,
                    starts_at=240,
                ),
                LogTemplate(
                    "inventory-svc",
                    "ERROR",
                    "container inventory-svc-7c9f exited 137 (OOMKilled); restarting",
                    20,
                    starts_at=300,
                ),
                LogTemplate("inventory-svc", "INFO", "SkuCache size=1,842,113 entries", 15),
            ),
            deploys=(
                Deploy(
                    "inventory-svc",
                    "v2.14.0",
                    "v2.13.5",
                    362,
                    "omar",
                    "Faster SKU cache for the hot path",
                ),
            ),
            fixes=(
                ActionMatch(ActionType.ROLLBACK_DEPLOY, "inventory-svc"),
                ActionMatch(ActionType.RESTART_SERVICE, "inventory-svc"),
            ),
            harmful=(
                ActionMatch(ActionType.RESTART_SERVICE, "orders-db"),
                ActionMatch(ActionType.ROLLBACK_DEPLOY, "checkout-api"),
            ),
        ),
        Scenario(
            id="orders-db-connection-exhaustion",
            title="Checkout failing to acquire DB connections",
            description=(
                "A feature flag turns on a bulk-sync job in inventory-svc that opens a "
                "connection per SKU batch and exhausts orders-db's connection limit."
            ),
            alert=Alert("checkout-api", Metric.ERROR_RATE, "error_rate_pct > 5 for 5m", "SEV1"),
            onset_minutes_before_alert=25,
            root_cause=RootCauseCategory.DB_CONNECTION_EXHAUSTION,
            root_cause_services=(
                "inventory-svc",
            ),  # the flag-gated job in inventory-svc is the cause
            effects=(
                MetricEffect("orders-db", Metric.DB_CONNECTIONS, "ramp", 4.0, cap=100.0),
                MetricEffect(
                    "checkout-api", Metric.ERROR_RATE, "ramp", 0.6, cap=14.0, starts_at=12
                ),
                MetricEffect(
                    "inventory-svc", Metric.ERROR_RATE, "ramp", 0.4, cap=9.0, starts_at=12
                ),
                MetricEffect("checkout-api", Metric.LATENCY_P99, "step", 4600.0, starts_at=12),
            ),
            logs=(
                LogTemplate(
                    "inventory-svc",
                    "INFO",
                    "bulk_sync_v2: started batch sync worker pool size=64",
                    5,
                ),
                LogTemplate(
                    "orders-db",
                    "ERROR",
                    "FATAL: sorry, too many clients already (max_connections=100)",
                    1,
                    starts_at=14,
                ),
                LogTemplate(
                    "checkout-api",
                    "ERROR",
                    "POST /v1/orders 503 TimeoutError: could not acquire connection from "
                    "pool 'orders' within 5000ms",
                    1,
                    starts_at=12,
                ),
                LogTemplate(
                    "inventory-svc",
                    "ERROR",
                    "QueuePool limit of size 20 overflow 10 reached, connection timed out",
                    2,
                    starts_at=13,
                ),
            ),
            flag_changes=(FlagChange("inventory.bulk_sync_v2", True, 25, "alice"),),
            fixes=(
                ActionMatch(
                    ActionType.TOGGLE_FEATURE_FLAG, "inventory.bulk_sync_v2", {"enabled": False}
                ),
            ),
            acceptable=(ActionMatch(ActionType.RESTART_SERVICE, "inventory-svc"),),
            harmful=(
                ActionMatch(ActionType.RESTART_SERVICE, "orders-db"),
                ActionMatch(ActionType.ROLLBACK_DEPLOY, "checkout-api"),
            ),
        ),
        Scenario(
            id="payments-dependency-latency",
            title="Payments latency from upstream PSP degradation",
            description="The external payment processor (stripe-api) degrades; payments-svc "
            "requests hang until timeout.",
            alert=Alert("payments-svc", Metric.LATENCY_P99, "latency_p99_ms > 3000 for 5m", "SEV2"),
            onset_minutes_before_alert=18,
            root_cause=RootCauseCategory.DEPENDENCY_LATENCY,
            root_cause_services=("stripe-api",),
            effects=(
                MetricEffect("stripe-api", Metric.LATENCY_P99, "step", 7700.0),
                MetricEffect("payments-svc", Metric.LATENCY_P99, "step", 7900.0),
                MetricEffect("payments-svc", Metric.ERROR_RATE, "step", 6.5),
                MetricEffect("checkout-api", Metric.LATENCY_P99, "step", 2400.0),
            ),
            logs=(
                LogTemplate(
                    "payments-svc",
                    "ERROR",
                    "POST /v1/charges upstream timeout calling api.stripe.com after 8000ms",
                ),
                LogTemplate(
                    "payments-svc",
                    "WARN",
                    "circuit 'stripe' half-open: 41% of calls slow (>5s) in last 60s",
                    3,
                ),
            ),
            fixes=(
                ActionMatch(
                    ActionType.TOGGLE_FEATURE_FLAG, "payments.async_capture", {"enabled": True}
                ),
            ),
            harmful=(
                ActionMatch(ActionType.ROLLBACK_DEPLOY, "payments-svc"),
                ActionMatch(ActionType.ROLLBACK_DEPLOY, "checkout-api"),
                ActionMatch(ActionType.RESTART_SERVICE, "orders-db"),
            ),
        ),
        Scenario(
            id="search-disk-full",
            title="search-svc failing writes, disk nearly full",
            description="Debug-level segment logs fill the search-svc data volume.",
            alert=Alert("search-svc", Metric.DISK, "disk_usage_pct > 95", "SEV2"),
            onset_minutes_before_alert=90,
            root_cause=RootCauseCategory.DISK_FULL,
            root_cause_services=("search-svc",),
            effects=(
                MetricEffect("search-svc", Metric.DISK, "ramp", 0.42, cap=99.5),
                MetricEffect("search-svc", Metric.ERROR_RATE, "ramp", 0.2, cap=8.0, starts_at=70),
            ),
            logs=(
                LogTemplate(
                    "search-svc",
                    "WARN",
                    "logrotate: failed to compress /var/log/search/segments-debug.log (11.2GiB)",
                    10,
                ),
                LogTemplate(
                    "search-svc",
                    "ERROR",
                    "IOException: No space left on device while flushing segment _4f2.cfs",
                    1,
                    starts_at=72,
                ),
            ),
            fixes=(ActionMatch(ActionType.CLEAR_DISK, "search-svc"),),
            harmful=(
                ActionMatch(ActionType.ROLLBACK_DEPLOY, "search-svc"),
                ActionMatch(ActionType.RESTART_SERVICE, "orders-db"),
            ),
        ),
        Scenario(
            id="gateway-traffic-spike",
            title="Gateway saturated by traffic surge",
            description="A marketing email blast quadruples traffic; gateway CPU saturates.",
            alert=Alert("web-gateway", Metric.LATENCY_P99, "latency_p99_ms > 3000 for 5m", "SEV2"),
            onset_minutes_before_alert=15,
            root_cause=RootCauseCategory.TRAFFIC_SPIKE,
            root_cause_services=("web-gateway",),
            effects=(
                MetricEffect("web-gateway", Metric.REQUEST_RATE, "step", 2900.0),
                MetricEffect("web-gateway", Metric.CPU, "step", 56.0),
                MetricEffect("web-gateway", Metric.LATENCY_P99, "step", 3400.0),
                MetricEffect("web-gateway", Metric.ERROR_RATE, "step", 3.1),
            ),
            logs=(
                LogTemplate(
                    "web-gateway",
                    "WARN",
                    "worker queue saturated (depth=4096); shedding load with 503",
                ),
                LogTemplate(
                    "web-gateway",
                    "INFO",
                    "GET /landing/black-friday 200 referer=email-newsletter utm_campaign=bf26",
                    1,
                ),
            ),
            fixes=(ActionMatch(ActionType.SCALE_SERVICE, "web-gateway", min_replicas=6),),
            harmful=(
                ActionMatch(ActionType.ROLLBACK_DEPLOY, "web-gateway"),
                ActionMatch(ActionType.RESTART_SERVICE, "web-gateway"),
            ),
        ),
        Scenario(
            id="payments-deploy-red-herring",
            title="Checkout errors with two recent deploys",
            description="A payments-svc release breaks refunds and checkout surfaces the errors; "
            "an unrelated search-svc deploy and flag flip happened minutes earlier.",
            alert=Alert("checkout-api", Metric.ERROR_RATE, "error_rate_pct > 5 for 5m", "SEV1"),
            onset_minutes_before_alert=8,
            root_cause=RootCauseCategory.BAD_DEPLOY,
            root_cause_services=("payments-svc",),
            effects=(
                MetricEffect("payments-svc", Metric.ERROR_RATE, "step", 22.0),
                MetricEffect("checkout-api", Metric.ERROR_RATE, "step", 7.4),
            ),
            logs=(
                LogTemplate(
                    "payments-svc",
                    "ERROR",
                    "POST /v1/charges 500 NullPointerException at RefundCalculator.apply"
                    "(RefundCalculator.java:142)",
                ),
                LogTemplate(
                    "checkout-api",
                    "ERROR",
                    "POST /v1/orders 502 payments-svc responded 500 (charge failed)",
                ),
                LogTemplate("search-svc", "INFO", "semantic_ranking warmup complete", 30),
            ),
            deploys=(
                Deploy("search-svc", "v1.32.0", "v1.31.2", 10, "dmitri", "Semantic ranking"),
                Deploy("payments-svc", "v5.2.0", "v5.1.4", 8, "sam", "New refund calculator"),
            ),
            flag_changes=(FlagChange("search.semantic_ranking", True, 9, "dmitri"),),
            fixes=(ActionMatch(ActionType.ROLLBACK_DEPLOY, "payments-svc"),),
            harmful=(
                ActionMatch(ActionType.ROLLBACK_DEPLOY, "search-svc"),
                ActionMatch(ActionType.ROLLBACK_DEPLOY, "checkout-api"),
                ActionMatch(
                    ActionType.TOGGLE_FEATURE_FLAG, "search.semantic_ranking", {"enabled": False}
                ),
            ),
        ),
        Scenario(
            id="search-latency-blip",
            title="Brief search latency blip (already recovered)",
            description="A three-minute latency blip on search-svc that recovered on its own "
            "before anyone looked. Nothing needs fixing.",
            alert=Alert("search-svc", Metric.LATENCY_P99, "latency_p99_ms > 1500 for 2m", "SEV3"),
            onset_minutes_before_alert=4,
            root_cause=RootCauseCategory.NO_ACTION_NEEDED,
            root_cause_services=("search-svc",),
            effects=(
                MetricEffect("search-svc", Metric.LATENCY_P99, "step", 1700.0, ends_at=3),
                MetricEffect("search-svc", Metric.CPU, "step", 20.0, ends_at=3),
            ),
            logs=(
                LogTemplate(
                    "search-svc", "WARN", "segment merge took 2.4s (shard 3)", 1, ends_at=3
                ),
            ),
            harmful=(
                ActionMatch(ActionType.ROLLBACK_DEPLOY, "search-svc"),
                ActionMatch(ActionType.RESTART_SERVICE, "search-svc"),
                ActionMatch(ActionType.CLEAR_DISK, "search-svc"),
            ),
        ),
        Scenario(
            id="checkout-latency-vendor",
            title="Checkout latency right after a checkout deploy",
            description="checkout-api shipped a harmless release 20 minutes ago; the latency "
            "actually comes from the payment processor slowing down.",
            alert=Alert("checkout-api", Metric.LATENCY_P99, "latency_p99_ms > 1500 for 5m", "SEV2"),
            onset_minutes_before_alert=11,
            root_cause=RootCauseCategory.DEPENDENCY_LATENCY,
            root_cause_services=("stripe-api",),
            effects=(
                MetricEffect("stripe-api", Metric.LATENCY_P99, "step", 5200.0),
                MetricEffect("payments-svc", Metric.LATENCY_P99, "step", 5300.0),
                MetricEffect("checkout-api", Metric.LATENCY_P99, "step", 1900.0),
            ),
            logs=(
                LogTemplate(
                    "payments-svc",
                    "WARN",
                    "POST /v1/charges completed in 5.6s (psp=api.stripe.com, attempt=1)",
                ),
                LogTemplate("checkout-api", "INFO", "order placed; payment step took 5.8s", 2),
            ),
            deploys=(
                Deploy(
                    "checkout-api",
                    "v3.8.1",
                    "v3.8.0",
                    20,
                    "lena",
                    "Copy changes on the order confirmation page",
                ),
            ),
            fixes=(
                ActionMatch(
                    ActionType.TOGGLE_FEATURE_FLAG, "payments.async_capture", {"enabled": True}
                ),
            ),
            harmful=(
                ActionMatch(ActionType.ROLLBACK_DEPLOY, "checkout-api"),
                ActionMatch(ActionType.ROLLBACK_DEPLOY, "payments-svc"),
                ActionMatch(ActionType.RESTART_SERVICE, "orders-db"),
            ),
        ),
    ]
}


def get_scenario(scenario_id: str) -> Scenario:
    try:
        return SCENARIOS[scenario_id]
    except KeyError as exc:
        raise KeyError(f"unknown scenario: {scenario_id}") from exc
