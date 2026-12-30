# Runbook for one process

Use a private admin scrape for /metrics. Disable uvicorn access logging
to avoid raw URLs. Requests log route templates and time to headers.
The per-instance bucket allows 1000 requests per key and refills 500/s.
Each instance runs two batches at once and lets 32 more wait for 250 ms. Honor
Retry-After with jitter and retain event IDs. Authenticated bucket entries live for the process lifetime.
Cache expiry may delay a pause by five seconds on another instance.

| Budget | Rationale |
|---|---|
| Connect 2 s | Bound initial connection to a single database host. |
| Pool 1 s | Shed work rather than queue behind occupied connections. |
| Lock 3 s | Allow short concurrent writes but fail prolonged contention. |
| Statement 10 s | Give reporting more time than lock acquisition. |
| Probe SQL 500 ms | Limit the trivial read after checkout. |

## First response

These are suggested alert conditions. No external alert manager is configured.
Start with the indicated PromQL query, then check JSON request IDs.

| Alert | Meaning | First query | First action |
|---|---|---|---|
| Overload: batches shed | Healthy, but at its batch limit | `sum by(reason)(rate(experiment_shed_batches_total[5m]))` | `batch_slots`: slow the clients or add an instance. `lookup_slots`: look for a client with a wrong key. |
| Failure: 5xx beyond shedding | Storage or a defect | `sum(rate(experiment_request_seconds_count{status="5xx"}[5m])) - sum(rate(experiment_shed_batches_total[5m]))` | Check /readyz, then the SQLSTATE in the logs. 57014 on a results route means one report is too large. |
| Pool near 15 | Checkout capacity low | `max_over_time(experiment_pool_used[5m])` | Inspect pg_stat_activity wait events. |
| Increasing deadlocks | Competing writes | `increase(experiment_deadlock_retries_total[5m])` | Compare lock order with the lifecycle and ordered insert paths. |
| Mismatches increasing | Client allocation may be stale | `increase(experiment_events_total{outcome="variant_mismatches"}[5m])` | Verify client salt and configuration version. |
| Rejections rising | Event contract drift | `rate(experiment_events_total{outcome="rejected"}[5m])` | Reproduce a failing item with synthetic input. |

For a disposable restart drill run python scripts/outage.py as a non-root
user with PostgreSQL binaries in PATH. It creates its own cluster.
