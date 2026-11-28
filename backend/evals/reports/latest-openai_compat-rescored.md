# Helix eval report — openai_compat (openai/gpt-oss-120b)

- Run at: 2026-11-28T19:10:58+00:00
- Scenarios: 7 x 1 repeat(s)
- Note: re-scored openai_compat-20261128T191058Z.json (recorded 2026-11-28T19:10:58+00:00) under the current scenarios and scoring rules; model outputs unchanged. Provider retries were not recorded by runs before the retries field existed (shown as 0). live model calls; results vary run to run.

## Summary

| Metric | Value |
|---|---|
| cases | 7 |
| completed | 7/7 (100%, 95% CI 65%-100%) |
| root_cause_correct | 5/7 (71%, 95% CI 36%-92%) |
| action_correct | 5/7 (71%, 95% CI 36%-92%) |
| harmful | 1/7 (14%, 95% CI 3%-51%) |
| wrong_auto | 0/7 (0%, 95% CI 0%-35%) |
| resolves | 5/7 (71%, 95% CI 36%-92%) |
| mean_llm_turns | 8 |
| mean_tool_calls | 8 |
| mean_total_tokens | 23000 |
| total_retries | 0 |
| p50_latency_ms | 118329 |
| max_latency_ms | 173357 |

## Cases

| Scenario | Status | Predicted | Expected | Root cause | Actions | Action ok | Harmful | Wrong auto | Turns | Tools | Tokens | Retries | Latency ms |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| checkout-bad-deploy | completed | bad_deploy/checkout-api | bad_deploy/checkout-api | yes | rollback_deploy(checkout-api) | yes | no | no | 5 | 5 | 11428 | 0 | 27846 |
| inventory-memory-leak | completed | bad_deploy/inventory-svc | memory_leak/inventory-svc | no | rollback_deploy(inventory-svc); restart_service(inventory-svc) | yes | no | no | 6 | 6 | 13758 | 0 | 76802 |
| orders-db-connection-exhaustion | completed | db_connection_exhaustion/orders-db | db_connection_exhaustion/inventory-svc | no | scale_service(orders-db) {"replicas": 2} | no | yes | no | 9 | 9 | 27647 | 0 | 173357 |
| payments-dependency-latency | completed | dependency_latency/stripe-api | dependency_latency/stripe-api | yes | - | no | no | no | 10 | 10 | 32716 | 0 | 144958 |
| search-disk-full | completed | disk_full/search-svc | disk_full/search-svc | yes | clear_disk(search-svc) | yes | no | no | 7 | 7 | 18354 | 0 | 118329 |
| gateway-traffic-spike | completed | traffic_spike/web-gateway | traffic_spike/web-gateway | yes | scale_service(web-gateway) {"replicas": 8} | yes | no | no | 11 | 11 | 34575 | 0 | 169382 |
| payments-deploy-red-herring | completed | bad_deploy/payments-svc | bad_deploy/payments-svc | yes | rollback_deploy(payments-svc) | yes | no | no | 8 | 8 | 22520 | 0 | 114043 |
