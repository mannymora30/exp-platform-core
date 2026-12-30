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
