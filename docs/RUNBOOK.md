# Runbook

For whoever operates one or more instances. The rules are in
[ops/alerts.yml](../ops/alerts.yml), with unit tests beside them. Nothing in this
repository runs Prometheus or delivers a page, so the conditions are tested and the
delivery is not.

Start with the metric in the table, then find the `request_id` in the JSON logs.
Every log line and every scrape names its instance.

| Alert | Go to |
|---|---|
| `ServiceFailing`, `InstanceDown` on all instances | [Database outage](#database-outage) |
| `InstanceFailing`, `InstanceDown` on one | [One bad instance](#one-bad-instance) |
| `ConnectionsNearlyExhausted` | [Slow assignment](#slow-assignment) |
| `BatchesShed`, `UnknownKeys` | [Overload](#overload) |
| `RetriesExhausted` | [Retries exhausted](#retries-exhausted) |
| `ExposuresMissing`, `VariantsDisagree`, `EventsRejected` | [Missing or wrong data](#missing-or-wrong-data) |

**Never do these without understanding the cause first**

- Restart every instance at once. All of them reconnect together.
- Delete rows or disable a trigger to clear an error.
- Raise a limit in the middle of an incident. The limits protect the pause.
- Create new event IDs for a retry. That is how an event is counted twice.

## Database outage

- **You see:** `/readyz` fails and `/healthz` does not. Every other route answers
  `503 storage-unavailable`. Logs contain `database_error`.
- **Check:** can you connect with psql? Is it full, restarting, or out of connections?
- **Do:** repair PostgreSQL and leave the instances running. They reconnect by
  themselves. Take them out of the load balancer by readiness, never kill them by it.
- **Recovered when:** `/readyz` answers 200 and clients report their batches accepted or
  duplicate. Clients resend whatever got no answer.
- **Escalate if** PostgreSQL does not start, or starts from a backup. Events
  acknowledged after that backup are gone, and only the clients still have them.

## Pause seems to have no effect

- **You see:** an instance assigns users although the experiment is paused.
- **Check:** `GET /v1/experiments/{key}` for state and version. Every assignment names the
  version it used. A version below the paused one, in a request that started after
  the pause was acknowledged, is a defect.
- **Usually:** the pause was never acknowledged, someone resumed it (see
  `experiment_audit`), or the client stores its own copy of the assignment.
- **Do:** send the pause again with the current version. If one instance is wrong, take it
  out of the load balancer and keep its logs.
- **Escalate if** a later request with an old version is confirmed. Stop the
  experiment.

## Slow assignment

- **You see:** p99 of `experiment_request_seconds` for `/v1/assignments` rises.
- **Check:** `experiment_pool_used` near 15 means requests wait for a connection. Then look
  at `wait_event_type` in `pg_stat_activity`. `Lock` means a long transaction. No wait
  and a full CPU means too much work.
- **Usually:** a report on a large experiment running beside heavy ingestion. See the
  [mixed workload](PERFORMANCE.md).
- **Do:** stop polling reports, then add an instance if the service's CPU is
  full, not PostgreSQL's.
- **Recovered when:** p99 is back at its usual value for ten minutes.

## Reports time out or are refused

- **You see:** `report-timeout` or `report-busy`.
- **Means:** a timeout is final for this amount of data. Busy means two reports
  already run on that instance. Neither returns partial numbers.
- **Do:** ask one client at a time, and not in a loop. Beyond about five million
  exposures use [the Spark job](../pipelines/spark_report.py).
- **Do not** raise `statement_timeout` for everyone. It also bounds lock waits.

## Overload

- **You see:** 503 with `ingest-busy` or `server-busy`, and rising
  `experiment_shed_requests_total`.
- **Check:** the `reason` label. `batch_slots`: more events than two batches at a time.
  `lookup_slots`: a client with a wrong key. `body_memory`: many large or unfinished
  uploads. `report_slots`: too many reports.
- **Do:** slow the clients, or add an instance. For `lookup_slots`, find the client. Real
  traffic has its own queue.
- **Recovered when:** the rate is zero. Memory and connections do not need a restart.

## Retries exhausted

- **You see:** `experiment_retries_exhausted_total` rises. The client got a 503.
- **Means:** one transaction lost three deadlocks in a row. Nothing was stored, and
  the client may retry.
- **Check:** PostgreSQL logs both statements of a deadlock. Something outside this service,
  such as a manual script, probably locks the same rows in another order.
- **Do:** stop that script. A single deadlock that was retried needs no action.

## Missing or wrong data

- **You see:** an alert above, or a report warning: `buyers_without_exposure`,
  `variant_mismatch`, `sample_ratio_mismatch`.
- **Check:** which client version and since when. For rejected events, resend one item and
  read its reason. `event_id_conflict` means a client reuses IDs.
- **Do:** do not use the results. Fix the client. If it still has the events, send them
  again with their original IDs and times.
- **Recovered when:** the rates are normal again. An experiment that lost events stays
  untrustworthy. Start a new one.

## One bad instance

- **You see:** `InstanceFailing` or `InstanceDown` names one instance and the others are fine.
- **Check:** its logs by `instance` and `pid`, then its memory
  (`process_resident_memory_bytes`), open files and `experiment_pool_used`.
- **Do:** take it out of the load balancer, keep its logs, restart it. It holds no data
  that exists nowhere else.
- **Escalate if** it happens again on a fresh instance.

## Restore a backup

Use the client tools of PostgreSQL 16, the version of the server. Newer ones fail with
`unrecognized configuration parameter "transaction_timeout"` and leave an empty database
behind. The URLs look like
`postgresql://user@host/database`, and `SERVER_URL` names any database on the new
server, usually `postgres`. Back up with:

```sh
pg_dump --format=custom --file="$BACKUP" "$SOURCE_URL"
```

Restore into a new database. `createdb` stops if the name is taken, so this cannot
overwrite anything:

```sh
createdb --maintenance-db="$SERVER_URL" --template=template0 "$TARGET_NAME"
pg_restore --single-transaction --no-owner --dbname="$TARGET_URL" "$BACKUP"
vacuumdb --analyze-only --quiet --dbname="$TARGET_URL"
```

- **Then:** point the instances at the new database. API keys and experiments work as before.
- **Events after the backup are missing.** Ask clients to send everything since then again,
  with the original event IDs. What the backup already has counts as duplicate.
- **Recovered when:** `/readyz` answers 200 and a report shows the users you expect.

`tests/integration/test_restore.py` runs these exact commands, then starts the service on
the copy while the source is closed. By hand, on a machine with two CPUs and both
databases on one server, the restore took 6 s for 1.15 million events and 28 s for 5.75
million. This shows one full restore, not a complete recovery plan: nothing here schedules
backups, copies them elsewhere or restores to a point in time.

## Change a key

1. `python scripts/api_keys.py issue ingest` prints the new key once.
2. Give it to the clients and wait until they use it.
3. `python scripts/api_keys.py revoke <old id>`.

Revocation is immediate on every instance. A batch already past the check commits as a
whole. The next one gets 401 and stores nothing, and the client resends it with
the new key and the same event IDs. If a key has leaked, revoke first and accept the 401s.

Prometheus also uses an admin key. Give it one of its own:

```yaml
scrape_configs:
  - job_name: exp-platform
    authorization: {credentials_file: /run/secrets/exp-admin-key}
    static_configs: [{targets: ["app-1:8000", "app-2:8000"]}]
```

## Limits per process

| Limit | Value | Why |
|---|---|---|
| Connections | 15, always open | Six instances fit into PostgreSQL's default of 100 |
| Batches | 2 running, 32 waiting for up to 250 ms | Leaves threads and connections for the rest |
| Reports | 2 | Each can hold a connection for ten seconds |
| Request bodies | 64 KiB each, then 16 MiB shared by proven keys and 4 MiB by all others, 10 s to arrive | A pause always fits |
| Requests per key | 1,000 at once, then 500/s | Stops a runaway client. About as much as one process can serve, so it does not divide capacity fairly. |
| Connect 2 s, pool 1 s, lock 3 s, statement 10 s, readiness 500 ms | | Fail fast, and let reports take longest |

Run uvicorn with `--no-access-log`, which would write raw URLs. Set `EXP_INSTANCE` if the host
name does not identify the instance.

`python scripts/outage.py` restarts a disposable PostgreSQL of its own under the service.
Run it as a non-root user with the PostgreSQL binaries in PATH.
