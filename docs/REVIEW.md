# Review before release

What a review of the finished service looked for, what it found, and what is still
open. Baseline: `ee71ba8`. Suspicions were tested on that code first. A finding counts as
confirmed only if a test failed because of it.

## How I tested the service

**Manuel “Manny” Almanzar, project owner and reviewer.** I directed the testing
and reviewed the results. I wanted to know what would happen when two servers
disagreed, a client lost a reply, or a report looked convincing for the wrong reasons.

- **Pause across two servers.** With a five-second cache, all 113 requests that
  started after a confirmed pause still received assignments. The fix checks
  the configuration version in PostgreSQL. The [regression test](../tests/integration/test_instances.py)
  requires zero assignments for requests that begin and end inside a pause.
  [Mixed traffic exposed a second problem](FAILURES.md#12-that-fix-made-mixed-traffic-collapse):
  the first fix slowed assignments when events arrived at the same time.
- **Lost reply.** The [retry test](../tests/integration/test_faults.py) drops
  the reply after PostgreSQL commits. It resends the same 40 event IDs, checks
  that all 40 are reported as duplicates, and compares the stored IDs with the
  original batch.
- **Misleading results.** In [300 seeded trials](../tests/statistical/test_tracking_bug.py),
  missing exposures made a real lift look like a loss every time. The split
  check flagged 289 trials. The other 11 show why a balanced split alone
  cannot prove that tracking is correct.

## Confirmed and fixed

| # | Severity | Finding on the baseline | Now | Guard |
|---|---|---|---|---|
| 1 | Critical | A second instance ignored an acknowledged pause for up to 5 s: 113 of 113 requests | 0 of more than 400 per run | `test_no_instance_assigns_after_an_acknowledged_pause` |
| 2 | High | After a ramp, two instances gave one user different answers | Always equal, also after a restart | `test_instances_agree_before_and_after_a_ramp_and_a_restart` |
| 3 | High | A crafted Host header skipped admission control: 35 batches at once | 2 | `test_no_spelling_of_the_url_skips_admission` |
| 4 | High | Unfinished uploads without a key grew memory by 190 MiB | About 10 MiB, and bounded | `test_unfinished_uploads_cannot_grow_memory_without_limit` |
| 5 | High | 30 slow reports made assignment fail | No failures | `test_slow_reports_do_not_starve_assignment` |
| 6 | High | A reused event ID lost an event and answered `duplicate` | Rejected as `event_id_conflict` | `test_a_reused_id_with_different_content_is_reported` |
| 7 | High | Missing exposures looked like a quiet experiment | Counted, warned about, and alerted on | `test_missing_exposures_are_reported_even_when_nothing_else_looks_wrong` |
| 8 | High | Five advisories in Starlette 0.50, one in pytest 8.4 | None known in the locked versions | `pip-audit`, run by hand |
| 9 | Medium | The connection pool opened and closed connections under load | 15 stay open | `test_connections_are_reused_under_load` |
| 10 | Medium | Metrics could not be read during a database outage | The last scraper still can | `test_outage_and_recovery` |
| 11 | Medium | Alerts summed all instances, so none named a bad one. Logs named no instance. | Both do | `ops/alerts_test.yml`, `test_privacy` |
| 12 | Medium | Only a README sentence kept the console local | It refuses every other host name | `test_callback` |
| 13 | Low | The demo wrote synthetic data into any database it was given | The name must contain "demo" | `test_demo_refuses_an_ordinary_database` |

Numbers 3 and 8 share a cause: the upgrade alone closes the bypass, and the changed check would
close it alone too.

[FAILURES.md](FAILURES.md#11-a-paused-experiment-kept-running-on-the-other-instance) explains
the important ones, and lists [suspicions that were not true](FAILURES.md#suspected-tested-and-not-true).

## Fifteen questions, answered

| Question | Answer | Evidence and limit |
|---|---|---|
| Can an acknowledged event be lost? | **Conditional** | Not by a crash of the service or of PostgreSQL. Both were killed during the [long test](PERFORMANCE.md#half-an-hour-with-failures) and every event was there. A lost disk or a restored backup loses what came after the backup. |
| Can a retry store an event twice? | **No** | The event ID is the primary key and never expires. `test_a_retry_is_safe_wherever_the_connection_dies`. A client that creates a new ID for a retry is counted twice. |
| Can a permanent failure be retried forever? | **No** | Only deadlocks are retried, three attempts at most. `test_permanent_errors_end_and_do_not_block_the_next_batch` |
| Can an abandoned request block ingestion? | **No** | Bodies have 10 s to arrive, locks 3 s, statements 10 s, and slots and memory are given back. `test_a_stalled_upload_is_ended`, `test_body_memory_is_given_back`, `test_uploads_without_a_key_cannot_crowd_out_real_batches` |
| Can concurrent commands corrupt an experiment? | **No** | `test_conflicting_commands_leave_one_valid_history`, `test_overlapping_starts_20_times` |
| Can two instances disagree about a user? | **Conditional** | Not in requests that start after a change was acknowledged. While a ramp commits, one request may see the old traffic and the next the new. Nobody changes variant either way. |
| Can an acknowledged pause be ignored? | **No** | Not by a request that starts later. One already in progress may finish. Clients that store assignments are outside the promise. |
| Can reports slow assignment down? | **Yes** | They share a CPU and a database. Two slots bound it. [Measured](PERFORMANCE.md#all-workloads-together). |
| Can an empty result pass for a good one? | **Conditional** | Missing exposures, broken splits and small samples are flagged. If a client loses exposures and purchases of all groups alike, nothing here can know. |
| Can a bad instance go unnoticed? | **Conditional** | Logs, metrics and alerts name it. Nothing in this repository collects them. |
| Can a revoked key still work? | **Conditional** | Not for a request that starts later, on any instance. During a database outage, the last key that scraped `/metrics` still reads counters. |
| Can test data reach real experiments? | **Conditional** | Tests and benchmarks create and drop their own databases, and the demo checks the name. An operator with the credentials can still insert anything. |
| Can the open console be exposed by accident? | **No** | It answers only to localhost. Someone who forwards the port on purpose and sets the Host header gets in, so it is not a login. |
| Can overload exhaust memory? | **Conditional** | Each connection may hold 64 KiB for ten seconds, and everything beyond that shares 20 MiB. Queues are bounded. The number of connections is not, so the open-file limit or a proxy has to bound it. |
| Does the service recover from an outage? | **Yes** | Without a restart. `test_outage_and_recovery`, and the long test. |

## What was scanned

| Tool | Covered | Result |
|---|---|---|
| pip-audit | Every locked dependency | 6 advisories before the upgrade, none after |
| gitleaks 8.24.3 | 97 commits, all branches | Nothing found |
| bandit | `src`, `dashboard`, `scripts`, `pipelines`, `benchmarks` | Low notes, and two warnings about SQL built from a string. Both join fixed text only, never request data. |
| trivy 0.77.0 | The container image, `ops/scan_image.sh` | None on Alpine. The Debian image it replaced had 255, of which 54 high and none with a fix. |

All were run by hand on December 31, 2026. No scanner proves that a program is safe, and
nobody outside the project has tested it. CI pins its actions by version tag, not by commit.

**Zero is not a clean bill.** Trivy lists
[no unfixed problems for Alpine](https://trivy.dev/docs/dev/coverage/os/alpine/), but it does
for Debian, so the two counts are not equal measures. What does count: glibc, systemd, dpkg,
perl, login and mount, which had many of the Debian findings, are not in the Alpine image. SQLite is, in version
3.54.1. One Debian finding, CVE-2026-159452, names every version before 3.55.0, so it may
apply without being listed. The service does not load SQLite.

## Do the tests notice?

24 deliberate bugs were planted in the changed code, one at a time. Four survived the
first round. Three were real gaps and got a test. The fourth showed a comparison that was not
needed, so it was removed.

## Open, and accepted for now

- **No erasure of one person's events.** Use synthetic data only. See
  [ARCHITECTURE.md §9](ARCHITECTURE.md#9-retention-and-erasure).
- **Limits apply per instance.** Two instances allow twice the rate.
- **The database is a single point of failure.** Assignment needs it and answers 503
  without it.
- **Reports beyond five million exposures** time out. The Spark job is the way past that,
  and nothing schedules it.
- **No TLS.** Something in front of the service has to provide it.
