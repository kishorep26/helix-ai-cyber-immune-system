# Runbook: Error spike after a release

**Applies to:** any service whose error rate jumps sharply within ~30 minutes of a deploy.

## Symptoms
- 5xx error rate rises as a step function (not a gradual ramp) right after a release.
- Stack traces in the service logs point at code paths touched by the release (e.g. `KeyError`, `NullPointerException`, serializer or schema errors).
- Downstream callers (gateway, checkout) report upstream 500/502s from the affected service.

## Diagnosis
1. List recent deploys for the alerting service **and its dependencies**. The faulty release is often in a dependency, not the service that alerted.
2. Correlate deploy timestamps with the start of the error spike. A deploy that happened *after* the spike began is not the cause.
3. Read ERROR logs for the suspect service; confirm the exception relates to the change summary.
4. Beware red herrings: an unrelated deploy or flag change near the same time with no matching errors is noise.

## Remediation
- **Roll back** the faulty release (`rollback_deploy` on the service that shipped it). This is HIGH risk and needs human approval.
- Do not roll back services whose logs are clean. Do not restart databases.
