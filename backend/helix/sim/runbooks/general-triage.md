# Runbook: General incident triage

1. Read the alert: which service, which metric, how severe.
2. Look at the service topology. Symptoms surface at callers; causes often live in dependencies.
3. For the alerting service and each dependency, check: error/latency metrics, ERROR logs, recent deploys, recent feature-flag changes.
4. Form one hypothesis that explains *all* the evidence, including timing.
5. Prefer the smallest, most reversible remediation that addresses the root cause. Risky actions (rollbacks, flag flips) go to a human for approval.
6. If evidence is inconclusive, say so with low confidence rather than guessing an action.
