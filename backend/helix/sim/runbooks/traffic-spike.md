# Runbook: Traffic surge / saturation

**Applies to:** CPU saturation and latency on the edge (`web-gateway`) caused by more traffic, not a code change.

## Symptoms
- `request_rate_rps` jumps several-fold as a step; CPU > 90%; queue saturation and load shedding (503).
- Logs show a common referrer or campaign (e.g. email newsletter, marketing push).
- No recent deploys correlated with the start.

## Diagnosis
1. Compare `request_rate_rps` to baseline. A 3x+ step without a deploy is organic or campaign traffic.
2. Rule out bad deploys and retries storms (check error logs for a single exception).

## Remediation
- `scale_service` the saturated service. Target at least 6 replicas for web-gateway during campaigns (LOW risk up to 8 replicas; above that needs approval).
- Restarting or rolling back will make things worse — it removes capacity during the surge.
