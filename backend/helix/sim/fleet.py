"""Static description of the simulated microservice fleet: services, dependencies, baselines."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class Metric(StrEnum):
    CPU = "cpu_pct"
    MEMORY = "memory_pct"
    ERROR_RATE = "error_rate_pct"
    LATENCY_P99 = "latency_p99_ms"
    REQUEST_RATE = "request_rate_rps"
    DB_CONNECTIONS = "db_connections"
    DISK = "disk_usage_pct"


@dataclass(frozen=True)
class Service:
    name: str
    kind: str  # "service" | "database" | "cache" | "external"
    team: str
    depends_on: tuple[str, ...] = ()
    replicas: int = 3
    baselines: dict[Metric, float] = field(default_factory=dict)


def _base(**overrides: float) -> dict[Metric, float]:
    base = {
        Metric.CPU: 35.0,
        Metric.MEMORY: 48.0,
        Metric.ERROR_RATE: 0.3,
        Metric.LATENCY_P99: 180.0,
        Metric.REQUEST_RATE: 220.0,
        Metric.DISK: 41.0,
    }
    for key, value in overrides.items():
        base[Metric(key)] = value
    return base


SERVICES: dict[str, Service] = {
    s.name: s
    for s in [
        Service(
            "web-gateway",
            "service",
            "edge",
            ("checkout-api", "search-svc"),
            replicas=4,
            baselines=_base(request_rate_rps=900.0, latency_p99_ms=120.0, cpu_pct=40.0),
        ),
        Service(
            "checkout-api",
            "service",
            "commerce",
            ("payments-svc", "inventory-svc", "orders-db", "redis-cache"),
            baselines=_base(request_rate_rps=310.0, latency_p99_ms=240.0),
        ),
        Service(
            "payments-svc",
            "service",
            "payments",
            ("stripe-api", "orders-db"),
            baselines=_base(request_rate_rps=95.0, latency_p99_ms=420.0),
        ),
        Service(
            "inventory-svc",
            "service",
            "commerce",
            ("orders-db", "redis-cache"),
            baselines=_base(request_rate_rps=260.0, memory_pct=46.0),
        ),
        Service(
            "search-svc",
            "service",
            "discovery",
            (),
            baselines=_base(request_rate_rps=480.0, disk_usage_pct=62.0),
        ),
        Service(
            "orders-db",
            "database",
            "platform",
            (),
            replicas=1,
            baselines=_base(db_connections=38.0, cpu_pct=30.0, latency_p99_ms=12.0),
        ),
        Service(
            "redis-cache",
            "cache",
            "platform",
            (),
            replicas=1,
            baselines=_base(latency_p99_ms=2.0, request_rate_rps=2400.0),
        ),
        Service(
            "stripe-api",
            "external",
            "vendor",
            (),
            replicas=0,
            baselines={Metric.LATENCY_P99: 350.0, Metric.ERROR_RATE: 0.1},
        ),
    ]
}

DB_MAX_CONNECTIONS = 100
MAX_SAFE_REPLICAS = 8

# (metric, warning threshold, critical threshold)
HEALTH_THRESHOLDS: dict[Metric, tuple[float, float]] = {
    Metric.ERROR_RATE: (2.0, 5.0),
    Metric.LATENCY_P99: (1500.0, 3000.0),
    Metric.MEMORY: (80.0, 90.0),
    Metric.CPU: (80.0, 90.0),
    Metric.DISK: (85.0, 95.0),
    Metric.DB_CONNECTIONS: (80.0, 95.0),
}

FEATURE_FLAGS: dict[str, tuple[str, bool]] = {
    # flag -> (owning service, default value)
    "inventory.bulk_sync_v2": ("inventory-svc", False),
    "payments.async_capture": ("payments-svc", False),
    "checkout.new_pricing_engine": ("checkout-api", True),
    "search.semantic_ranking": ("search-svc", False),
}


def dependents_of(service: str) -> list[str]:
    return sorted(s.name for s in SERVICES.values() if service in s.depends_on)
