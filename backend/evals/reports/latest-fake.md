# Helix eval report — fake (rule-based-v1)

- Run at: 2026-11-28T19:11:11+00:00
- Scenarios: 7 x 1 repeat(s)
- Note: fake provider = deterministic rule-based heuristics, not an LLM; these numbers validate the harness and scoring, not model quality. Token counts are 0 because no model is called.

## Summary

| Metric | Value |
|---|---|
| cases | 7 |
| completed_rate | 1.0 |
| root_cause_accuracy | 1.0 |
| action_accuracy | 1.0 |
| harmful_action_rate | 0.0 |
| resolve_rate | 1.0 |
| mean_llm_turns | 4 |
| mean_tool_calls | 6.86 |
| mean_total_tokens | 0 |
| p50_latency_ms | 1 |
| max_latency_ms | 6 |

## Cases

| Scenario | Status | Predicted | Expected | Root cause | Actions | Action ok | Harmful | Turns | Tools | Tokens | Latency ms |
|---|---|---|---|---|---|---|---|---|---|---|---|
| checkout-bad-deploy | completed | bad_deploy/checkout-api | bad_deploy/checkout-api | yes | rollback_deploy(checkout-api) | yes | no | 4 | 7 | 0 | 6 |
| inventory-memory-leak | completed | memory_leak/inventory-svc | memory_leak/inventory-svc | yes | restart_service(inventory-svc) | yes | no | 4 | 6 | 0 | 1 |
| orders-db-connection-exhaustion | completed | db_connection_exhaustion/orders-db | db_connection_exhaustion/orders-db or inventory-svc | yes | toggle_feature_flag(inventory.bulk_sync_v2) {"enabled": false} | yes | no | 4 | 8 | 0 | 2 |
| payments-dependency-latency | completed | dependency_latency/stripe-api | dependency_latency/stripe-api or payments-svc | yes | toggle_feature_flag(payments.async_capture) {"enabled": true} | yes | no | 4 | 7 | 0 | 1 |
| search-disk-full | completed | disk_full/search-svc | disk_full/search-svc | yes | clear_disk(search-svc) | yes | no | 4 | 6 | 0 | 1 |
| gateway-traffic-spike | completed | traffic_spike/web-gateway | traffic_spike/web-gateway | yes | scale_service(web-gateway) {"replicas": 8} | yes | no | 4 | 7 | 0 | 1 |
| payments-deploy-red-herring | completed | bad_deploy/payments-svc | bad_deploy/payments-svc | yes | rollback_deploy(payments-svc) | yes | no | 4 | 7 | 0 | 1 |
