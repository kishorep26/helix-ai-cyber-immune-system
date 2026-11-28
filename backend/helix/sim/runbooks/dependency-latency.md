# Runbook: Upstream / third-party dependency latency

**Applies to:** latency alerts where a service is waiting on an external dependency (e.g. the payment processor `stripe-api`).

## Symptoms
- p99 latency on the calling service jumps to its client timeout (e.g. 8000ms).
- Logs show `upstream timeout calling <host>` and circuit-breaker warnings.
- No recent deploy of the calling service; the dependency's own latency metric is elevated.

## Diagnosis
1. Query `latency_p99_ms` for the external dependency (`stripe-api`) and the caller.
2. Confirm there is no recent deploy of the caller — rolling back healthy code will not help.

## Remediation
- For payments: enable **async capture** (`toggle_feature_flag` `payments.async_capture` with `enabled=true`, MEDIUM risk). Charges are queued and captured when the processor recovers, so checkout stops blocking.
- Do not roll back or restart payments-svc for a vendor outage.
- Post to the vendor status channel and keep the incident open until upstream latency recovers.
