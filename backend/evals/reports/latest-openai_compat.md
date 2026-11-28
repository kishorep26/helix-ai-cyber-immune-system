# Helix eval report — openai_compat (openai/gpt-oss-120b)

- Run at: 2026-11-28T19:10:58+00:00
- Scenarios: 7 x 1 repeat(s)
- Note: live model calls; results vary run to run.

## Summary

| Metric | Value |
|---|---|
| cases | 7 |
| completed_rate | 1.0 |
| root_cause_accuracy | 0.857 |
| action_accuracy | 0.714 |
| harmful_action_rate | 0.0 |
| resolve_rate | 0.714 |
| mean_llm_turns | 8 |
| mean_tool_calls | 8 |
| mean_total_tokens | 23000 |
| p50_latency_ms | 118329 |
| max_latency_ms | 173357 |

## Cases

| Scenario | Status | Predicted | Expected | Root cause | Actions | Action ok | Harmful | Turns | Tools | Tokens | Latency ms |
|---|---|---|---|---|---|---|---|---|---|---|---|
| checkout-bad-deploy | completed | bad_deploy/checkout-api | bad_deploy/checkout-api | yes | rollback_deploy(checkout-api) | yes | no | 5 | 5 | 11428 | 27846 |
| inventory-memory-leak | completed | bad_deploy/inventory-svc | memory_leak/inventory-svc | no | rollback_deploy(inventory-svc); restart_service(inventory-svc) | yes | no | 6 | 6 | 13758 | 76802 |
| orders-db-connection-exhaustion | completed | db_connection_exhaustion/orders-db | db_connection_exhaustion/orders-db or inventory-svc | yes | scale_service(orders-db) {"replicas": 2} | no | no | 9 | 9 | 27647 | 173357 |
| payments-dependency-latency | completed | dependency_latency/stripe-api | dependency_latency/stripe-api or payments-svc | yes | - | no | no | 10 | 10 | 32716 | 144958 |
| search-disk-full | completed | disk_full/search-svc | disk_full/search-svc | yes | clear_disk(search-svc) | yes | no | 7 | 7 | 18354 | 118329 |
| gateway-traffic-spike | completed | traffic_spike/web-gateway | traffic_spike/web-gateway | yes | scale_service(web-gateway) {"replicas": 8} | yes | no | 11 | 11 | 34575 | 169382 |
| payments-deploy-red-herring | completed | bad_deploy/payments-svc | bad_deploy/payments-svc | yes | rollback_deploy(payments-svc) | yes | no | 8 | 8 | 22520 | 114043 |
