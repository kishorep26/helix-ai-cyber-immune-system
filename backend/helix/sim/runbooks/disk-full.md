# Runbook: Disk full

**Applies to:** `disk_usage_pct` > 95%, `No space left on device` errors.

## Symptoms
- Disk usage ramps steadily; writes start failing near 100%.
- `logrotate` failures, very large debug log files, segment flush errors.

## Diagnosis
1. Query `disk_usage_pct` over a few hours — a steady ramp means something is writing without cleanup.
2. Look for log-rotation failures and oversized log files in the service logs.

## Remediation
- `clear_disk` on the affected service: purges rotated/debug logs and temp files (LOW risk, auto-approved).
- Follow up: fix log levels / retention. A rollback is not needed unless a release changed logging.
