# What broke, and how each fix is guarded

Real failures found while building this project. Each one was reproduced before
it was fixed. Commands need a disposable database, as set up in
[DEVELOPMENT.md](DEVELOPMENT.md).

## 1. Two overlapping starts deadlocked

- **Symptom:** starting two overlapping experiments at once sometimes failed with
  a deadlock instead of "one wins, one gets 409".
- **Cause:** each transaction inserted its range into the GiST exclusion index,
  then waited for the other to finish.
- **Fix:** lock the layer row before the experiment row. The exclusion constraint
  still has the final say.
- **Guard:** `test_overlapping_starts_20_times`

## 2. Pausing deadlocked too, although its range never changed

- **Symptom:** a pause, the emergency stop, could fail because someone else tried
  to start an experiment.
- **Cause:** the exclusion index covers only running and paused experiments, so
  every change of state rewrites its entry even when the range stays the same.
- **Fix:** take the layer lock before every change to a started experiment, and
  retry the whole transaction at most twice after a deadlock. Reproduced in
  `bcc79a0`, fixed in `b1c562e`.
- **Guard:** `test_pause_resume_vs_overlapping_start`, `test_reservation_lock_order`

## 3. A busy stream of events blocked pauses for 12 seconds

- **Symptom:** with a shared lock on the experiment in every batch, one pause took
  12.6 s under eight writers. Without the lock, 133 pauses completed and the
  slowest took 0.51 s.
- **Cause:** shared locks overlapped, so the row was never free for the update.
- **Fix:** ingestion reads the experiment without locking it. An event that races
  a stop is stored, and the report applies the cutoff again.
- **Reproduce:** `BENCH_FOR_SHARE=1 uv run pytest -s tests/integration/test_pause_load.py`

## 4. The same batch in opposite orders

- **Symptom:** two retries of one batch, sorted differently, could deadlock.
- **Cause:** each held a unique-index entry that the other needed next.
- **Fix:** insert in event ID order, and retry the whole transaction on a deadlock.
- **Guard:** `test_opposite_order`, `test_real_deadlock_replay`

## 5. Waiting batches used up every worker thread

- **Symptom:** with 100 clients sending batches, a pause timed out after 2 s.
- **Cause:** a semaphore inside the route limited the work, but every waiting
  request already held one of about 40 worker threads.
- **Fix:** decide in ASGI middleware, before a thread is used. Reproduced in
  `5dea82e`, fixed in `bf5dec9`.
- **Guard:** `test_busy_batches_keep_their_route` in CI, `test_pause_under_pressure`
  as a benchmark

## 6. The fix for that one refused too much

- **Symptom:** at 60 batches a second with a report running, the service refused 12%
  of batches while its process was far from busy.
- **Cause:** with two slots and no waiting, any short overlap meant a refusal.
- **Fix:** let up to 32 batches wait at most 250 ms on the event loop, where waiting
  costs no thread.
- **Guard:** `test_a_batch_waits_briefly_for_a_slot`,
  `test_only_a_bounded_number_of_batches_may_wait`

## 7. Invalid keys could crowd out real clients

- **Symptom:** with both batch slots taken, a request with a made-up key got 503
  instead of 401. It was competing for the same slots as real traffic.
- **Cause:** the slot was taken before the key was checked.
- **Fix:** an unproven key first needs one of two separate lookup slots.
- **Guard:** `test_bad_keys_never_reach_the_batch_slots`,
  `test_unproven_keys_cannot_block_a_proven_client`

## 8. Large reports could never finish

- **Symptom:** a report on five million exposures needed 32.0 s, against a limit of
  10 s. The API called it `storage-unavailable`, which told clients to try again.
- **Cause:** the query sorted every event, then every user.
- **Fix:** read both indexes in unit order and merge them. A report that is still
  too slow now says `report-timeout`.
- **Guard:** `test_random_oracle` (300 random datasets, exact totals),
  `test_slow_report_is_not_reported_as_an_outage`. Timings are in
  [PERFORMANCE.md](PERFORMANCE.md).

## 9. The report became slower after five uses

- **Symptom:** the first five reports on a connection took 4.4 s with five
  million exposures. From the sixth on, they took 8.4 s with the same data.
- **Cause:** psycopg prepares a statement after five uses. PostgreSQL then chose a
  generic plan that could not see the size of the experiment.
- **Fix:** force a custom plan for this transaction.
- **Guard:** `test_repeated_reports_never_use_a_generic_plan`

## 10. The conflict message disappeared by itself

- **Symptom:** the browser test failed in one of four runs. The dashboard's
  "Conflict" message was gone before the test could read it.
- **Cause:** the error emptied the dropdown, which cleared the selection, which ran
  the callback again and overwrote the message.
- **Fix:** an error leaves the dropdown alone.
- **Guard:** `test_callback`, and `tests/browser/walkthrough.py` in CI

## 11. A paused experiment kept running on the other instance

- **Symptom:** with two processes, a pause was acknowledged by one and the other went on
  assigning. In 24 pauses, 113 of 113 requests that began afterwards were assigned. After a
  ramp, the two gave the same user different answers.
- **Cause:** each process cached configurations for five seconds. This was documented,
  and it was wrong for an emergency stop.
- **Fix:** every assignment reads the current version together with the key check. A
  remembered configuration is used only if its version matches.
- **Guard:** `test_no_instance_assigns_after_an_acknowledged_pause`,
  `test_instances_agree_before_and_after_a_ramp_and_a_restart`

## 12. That fix made mixed traffic collapse

- **Symptom:** alone, assignment became 0.5 ms slower. Beside ingestion, its median went from
  4 ms to more than 250 ms, and a third to a half of the batches were refused.
- **Cause:** the pool kept five connections and opened up to ten more, each closed after one
  query. A little extra work pushed the service over five, opening connections slowed it
  down, and that kept it over five.
- **Fix:** keep all 15 connections open, and check key and version in one statement.
  Measured apart on one machine, the first cut p99 to a third and the second cut the
  service's CPU by a quarter. Assignment now costs less than before number 11.
- **Guard:** `test_connections_are_reused_under_load`. The tests for number 11 all passed
  while this was broken. Only running the workloads [together](PERFORMANCE.md) showed it.

## 13. Slow reports took assignment down with them

- **Symptom:** while 30 reports waited on a locked table, assignments failed with 503.
- **Cause:** reports and assignments share 15 connections, and nothing limited reports.
- **Fix:** two reports per process. The third gets `503 report-busy` at once.
- **Guard:** `test_slow_reports_do_not_starve_assignment`

## 14. A crafted Host header skipped admission control

- **Symptom:** 35 batches ran at once instead of two when the Host header was
  `service/elsewhere?`.
- **Cause:** the check used `request.url.path`. Starlette 0.50 built that URL from the Host
  header (CVE-2026-48710), so it no longer matched the path the router used.
- **Fix:** read the path the router reads, and upgrade to a fixed Starlette.
- **Guard:** `test_no_spelling_of_the_url_skips_admission`

## 15. Uploads that never finish filled the memory

- **Symptom:** 150 connections that each sent almost 1 MB and stopped grew the process by
  190 MiB. They needed no valid key.
- **Cause:** every body was collected in memory before anything was checked. The limit of
  1 MiB applied per request, not in total, and there was no time limit.
- **Fix:** a shared budget for everything beyond 64 KiB per body, and ten seconds to arrive.
  The first version had one budget for all, and a second look showed the next hole: 44
  uploads without a key used it up, and real batches got 503. Proven keys now have 16 MiB
  and everyone else 4 MiB. The first attack costs about 10 MiB, and a pause works during it.
- **Guard:** `test_unfinished_uploads_cannot_grow_memory_without_limit`,
  `test_uploads_without_a_key_cannot_crowd_out_real_batches`

## 16. A reused event ID lost an event and called it a duplicate

- **Symptom:** a purchase sent with the ID of another purchase was dropped. The answer
  said `duplicate`, which clients read as success.
- **Cause:** deduplication compared the ID and ignored the content.
- **Fix:** compare the stored event. If it differs, the item is rejected as
  `event_id_conflict`.
- **Guard:** `test_a_reused_id_with_different_content_is_reported`

## 17. An experiment without exposures looked quiet, not broken

- **Symptom:** purchases arrived, no exposure ever did, and the report showed zero users
  without any warning about it.
- **Cause:** every check looked at exposed users. Nobody asked about the others.
- **Fix:** the report counts buyers without an exposure and warns above 1%. An alert fires when
  purchases arrive and exposures do not.
- **Guard:** `test_missing_exposures_are_reported_even_when_nothing_else_looks_wrong`,
  `ops/alerts_test.yml`

## Suspected, tested, and not true

| Suspicion | What the test showed |
|---|---|
| A crash leaves a batch half stored, or an ID stuck as "pending" | There is no pending state. The connection was cut before the insert, before the commit and after it. Each time the batch was fully there or fully absent, and a retry stored it once. `test_a_retry_is_safe_wherever_the_connection_dies` |
| A request that can never succeed is retried forever | One answer, one attempt, and the next batch goes through. `test_permanent_errors_end_and_do_not_block_the_next_batch` |
| Conflicting commands on two instances corrupt an experiment | About 60 of 360 random commands were accepted, and their audit versions have no gap and no illegal step. `test_conflicting_commands_leave_one_valid_history` |
| Revoking a key in the middle of a batch stores half of it | All or nothing, and the next request gets 401. `test_revoking_a_key_never_splits_a_batch` |
| The service needs a restart after a database outage | It recovers with the first request, with no connection or slot lost. `test_outage_and_recovery` |
| `%3A` in the URL skips admission like the Host header did | It does not. Same test as number 14. |
