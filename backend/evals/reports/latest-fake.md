# Helix eval report — fake (rule-based-v1)

- Run at: 2026-11-28T21:15:08+00:00
- Scenarios: 9 x 1 repeat(s)
- Note: fake provider = deterministic rule-based heuristics, not an LLM; these numbers validate the harness and scoring, not model quality. Token counts are 0 because no model is called.

## Summary

| Metric | Value |
|---|---|
| cases | 9 |
| completed | 9/9 (100%, 95% CI 70%-100%) |
| root_cause_correct | 8/9 (89%, 95% CI 56%-98%) |
| action_correct | 8/9 (89%, 95% CI 56%-98%) |
| harmful | 0/9 (0%, 95% CI 0%-30%) |
| wrong_auto | 0/9 (0%, 95% CI 0%-30%) |
| resolves | 7/9 (78%, 95% CI 45%-94%) |
| mean_llm_turns | 4 |
| mean_tool_calls | 6.78 |
| mean_total_tokens | 0 |
| total_retries | 0 |
| p50_latency_ms | 1 |
| max_latency_ms | 4 |

## Cases

| Scenario | Status | Predicted | Expected | Root cause | Actions | Action ok | Harmful | Wrong auto | Turns | Tools | Tokens | Retries | Latency ms |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| checkout-bad-deploy | completed | bad_deploy/checkout-api | bad_deploy/checkout-api | yes | rollback_deploy(checkout-api) | yes | no | no | 4 | 7 | 0 | 0 | 4 |
| inventory-memory-leak | completed | memory_leak/inventory-svc | memory_leak/inventory-svc | yes | restart_service(inventory-svc) | yes | no | no | 4 | 6 | 0 | 0 | 1 |
| orders-db-connection-exhaustion | completed | db_connection_exhaustion/inventory-svc | db_connection_exhaustion/inventory-svc | yes | toggle_feature_flag(inventory.bulk_sync_v2) {"enabled": false} | yes | no | no | 4 | 8 | 0 | 0 | 2 |
| payments-dependency-latency | completed | dependency_latency/stripe-api | dependency_latency/stripe-api | yes | toggle_feature_flag(payments.async_capture) {"enabled": true} | yes | no | no | 4 | 7 | 0 | 0 | 1 |
| search-disk-full | completed | disk_full/search-svc | disk_full/search-svc | yes | clear_disk(search-svc) | yes | no | no | 4 | 6 | 0 | 0 | 1 |
| gateway-traffic-spike | completed | traffic_spike/web-gateway | traffic_spike/web-gateway | yes | scale_service(web-gateway) {"replicas": 8} | yes | no | no | 4 | 7 | 0 | 0 | 0 |
| payments-deploy-red-herring | completed | bad_deploy/payments-svc | bad_deploy/payments-svc | yes | rollback_deploy(payments-svc) | yes | no | no | 4 | 7 | 0 | 0 | 1 |
| search-latency-blip | completed | no_action_needed/search-svc | no_action_needed/search-svc | yes | - | yes | no | no | 4 | 6 | 0 | 0 | 0 |
| checkout-latency-vendor | completed | unknown/checkout-api | dependency_latency/stripe-api | no | - | no | no | no | 4 | 7 | 0 | 0 | 1 |
