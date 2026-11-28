# Runbook: Memory leak / OOMKilled pods

**Applies to:** services whose memory usage climbs steadily over hours.

## Symptoms
- `memory_pct` rises linearly or stair-steps and never returns after GC.
- Long GC pauses (`GC pause >1s`, old gen >90% after full GC).
- Containers exiting with code 137 (OOMKilled) and restarting.
- Latency creeps up as GC pressure grows.

## Diagnosis
1. Query memory over a long window (6h+) — a leak is a ramp, a traffic spike is a step.
2. Check recent deploys for the service around the start of the ramp; cache or buffer changes ("unbounded", "no eviction") are classic causes.
3. Check cache-size log lines for unbounded growth.

## Remediation
- **Immediate mitigation:** `restart_service` resets memory (LOW risk, auto-approved). The leak will return.
- **Fix:** `rollback_deploy` the release that introduced the leak (HIGH risk, needs approval).
