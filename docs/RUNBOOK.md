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

The rules are in [ops/alerts.yml](../ops/alerts.yml), with unit tests beside them. Nothing
in this repository runs Prometheus or delivers a page. Start with the query, then find the
request ID in the JSON logs.

| Alert | Meaning | First query | First action |
|---|---|---|---|
| `ServiceFailing` (page) | 5xx beyond shedding: storage or a defect | `sum by(route)(rate(experiment_request_seconds_count{status="5xx"}[5m]))` | Check /readyz, then the SQLSTATE in the logs. 57014 on a results route means one report is too large. |
| `ConnectionsNearlyExhausted` (page) | Near the limit of 15 connections | `max_over_time(experiment_pool_used[5m])` | Inspect wait events in pg_stat_activity. |
| `BatchesShed` | Healthy, but at its batch limit | `sum by(reason)(rate(experiment_shed_batches_total[5m]))` | Slow the clients or add a process. |
| `UnknownKeys` | A client uses a wrong or revoked key | the same query | Find the client. Real traffic has its own queue and is not affected. |
| `VariantsDisagree` | Clients show a variant we did not assign | `rate(experiment_events_total{outcome="variant_mismatches"}[15m])` | Compare the client's salt and configuration version. Do not trust results until it is fixed. |
| `EventsRejected` | The event format drifted | `rate(experiment_events_total{outcome="rejected"}[15m])` | Resend one failing item and read its reason. |

Rising `experiment_deadlock_retries_total` is worth a look, not a page: the retry already
handled it.

`/metrics` needs an admin key. Give it to Prometheus as a file:

```yaml
scrape_configs:
  - job_name: exp-platform
    authorization: {credentials_file: /run/secrets/exp-admin-key}
    static_configs: [{targets: ["app:8000"]}]
```

For a disposable restart drill run python scripts/outage.py as a non-root
user with PostgreSQL binaries in PATH. It creates its own cluster.
