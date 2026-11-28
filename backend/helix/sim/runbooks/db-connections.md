# Runbook: Database connection exhaustion (orders-db)

**Applies to:** errors like `too many clients already`, `could not acquire connection from pool`, `QueuePool limit ... reached`.

## Symptoms
- `orders-db` `db_connections` pinned at `max_connections` (100).
- Many services that share the database fail at once with pool timeouts (checkout-api, inventory-svc).
- Latency on DB callers jumps to the pool acquisition timeout (~5000ms).

## Diagnosis
1. Query `db_connections` on orders-db. A ramp to the limit points at a new client opening connections aggressively.
2. Find who is holding connections: check ERROR/INFO logs of every service that depends on orders-db for new workers, batch jobs or pool size changes.
3. Check recent **feature flag changes** — batch jobs are often gated behind flags.

## Remediation
- Turn off the feature flag that enabled the connection-hungry job (`toggle_feature_flag` with `enabled=false`, MEDIUM risk).
- Restarting the offending service frees its connections temporarily.
- **Never restart orders-db** to clear connections: it drops in-flight transactions for every service.
