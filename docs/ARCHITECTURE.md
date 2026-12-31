# Architecture

**Review question:** Can the same shopper return tomorrow, see the same
variant, and have a delayed purchase counted once without losing everyone
who bought nothing?

This is a portfolio project, not a deployed service. See also the
[schema](../migrations/versions/0001_initial.py), the [HTTP contract](API.md) and
the [measurements](PERFORMANCE.md).

Each section is a decision record: context, choice, alternatives, cost, and what
would change it.

| Decision | Where | Evidence |
|---|---|---|
| PostgreSQL is the only coordinator. No Redis, queue or lock service. | [§1](#1-one-service-one-database), [§7](#7-several-instances-one-truth) | `test_instances.py`, two real processes |
| Assignment is a pure function of three hashes | [§2](#2-stable-assignment-and-mutual-exclusion) | `test_assignment_properties.py`, golden vectors |
| Constraints, not application checks, protect the rules that matter | [§3](#3-lifecycle-concurrency-and-audit) | `test_overlapping_starts_20_times` |
| One transaction per batch, acknowledged after commit | [§4](#4-event-durability-and-late-arrival) | `test_faults.py`, connection cut at each step |
| Only deadlocks are retried by the server | [§4](#which-failures-are-retried) | `test_real_deadlock_replay`, `test_permanent_errors_end_and_do_not_block_the_next_batch` |
| Reports have two slots per process | [§6](#6-admission-control) | `test_slow_reports_do_not_starve_assignment` |
| No assignment after an acknowledged pause, on any instance | [§7](#7-several-instances-one-truth) | `test_no_instance_assigns_after_an_acknowledged_pause` |
| Revocation is immediate, and the console answers only to localhost | [§8](#8-operations-and-access) | `test_revoking_a_key_never_splits_a_batch`, `test_callback` |

## 1. One service, one database

**Context.** Assignment needs a fast read path. Event acknowledgement needs
durability. The dashboard needs identical numbers to API clients.

**Choice.** FastAPI validates Pydantic v2 requests. SQLAlchemy 2.0 Core
manages PostgreSQL transactions; Alembic owns changes to the schema. Domain
functions have no database or web imports. Plain SQL computes sufficient
statistics; Python and SciPy perform inference. Dash calls HTTP only.

**Execution model.** Plain def endpoints use synchronous SQLAlchemy Core
and psycopg 3. FastAPI runs blocking database work in worker threads, not
on the event loop. Async could reduce thread use during long waits, but
would require async drivers and explicit transaction boundaries across awaits.
Synchronous calls keep lock ownership and rollback easy to follow. Measure
thread saturation, connection-pool waits and tail latency before changing it.
The migration is the only DDL source; Core table handles describe queries,
not deployment. Downgrade leaves the shared btree_gist extension installed.

**Alternative and cost.** Splitting services now would add failure boundaries
without a measured bottleneck. One database makes transactions easy to reason
about but ties ingestion and report capacity together.

**Revisit when** reports hurt assignment even with two report slots. The
[mixed workload](PERFORMANCE.md) shows where that starts. A read replica would
then take reports off the primary. Its cost is lag: a report could miss the newest
events and would have to say how old its data is.

## 2. Stable assignment and mutual exclusion

**Context.** Increasing traffic must never move an assigned unit. Experiments
in the same layer must never serve the same unit concurrently.

**Choice.** Use three purpose-separated SHA-256 inputs. Encode the purpose,
salt and unit ID in that order as UTF-8, each preceded by its four-byte
unsigned big-endian byte length. Do not normalize Unicode or trim IDs.
Interpret the first eight digest bytes as an unsigned big-endian integer,
then take the remainder modulo 10,000. There is no clock, randomness or I/O.

| Purpose | Salt | Rule |
| --- | --- | --- |
| layer | layer salt | Require the bucket to be in the half-open range |
| traffic | experiment salt | Require the bucket to be below traffic_bps |
| variant | experiment salt | Choose the first cumulative weight strictly above the bucket |

Check state first. Non-running returns not_running. A failed layer or
traffic check returns its corresponding reason. Otherwise return assigned
and the selected arm. A unit with traffic bucket 2600 is excluded at 1000
and included at 3000; its variant bucket is unchanged. Range boundaries
are inclusive at the start, exclusive at the end.

**Alternative and cost.** A single bucket for traffic and variants would
couple inclusion and treatment. Persisting assignments would create a write
on each lookup. Three hashes cost CPU and prevent changing encoding without
changing assignments. The mandated modulo mapping has negligible bias.

**Revisit when** the randomization unit changes. Start a new experiment
rather than rewriting a running experiment. Golden vectors protect encoding;
property tests cover ramping and exclusion. A fixed 100,000-unit sample
checks distribution and cross-experiment independence.

## 3. Lifecycle, concurrency and audit

**Context.** Two administrators can try to start overlapping experiments
after reading the same free range. An application-only check is unsafe.

**Choice.** New drafts have version 1. Start, pause, resume, stop and edit
each use a conditional update on the expected version. A stale update
changes no rows and returns 409. The transaction locks the experiment before
editing child rows and writes one full configuration snapshot with actor,
action and version. A deferred foreign key requires an audit row for the
current version. The repository advances the parent version on child-only
edits and replaces the submitted arrays in the same transaction. A single
read statement aggregates ordered variants and metrics so a concurrent edit
cannot mix parent and child versions. The same representation feeds the
response and audit. The database does not authenticate
the contents of the snapshot.

Running and paused experiments occupy their range. PostgreSQL's btree_gist
exclusion constraint detects overlapping reservations even when starts race.
Map exclusion violations to 409 using SQLSTATE 23P01 and the constraint
name. A real concurrent-start test exposed a GiST deadlock: two transactions
could wait on each other before either reported overlap. Take a PostgreSQL
FOR NO KEY UPDATE lock on the layer before the experiment row on first
start and every subsequent change, including pause, resume, stop and ramp.
Pause and resume keep the range but rewrite the GiST entry. The regression
test races those changes against an overlapping start. A deadlock (40P01)
rolls back the entire transaction; retry at most twice, rereading the
version and configuration. Other failures are not retried. This serializes
even disjoint changes in one layer, not changes in unrelated layers. The
exclusion constraint remains authoritative. Stopped experiments release their ranges
and cannot restart. Configuration is frozen after first start; only state
and increasing traffic can change. The first variant is control. Ordered
positive integer weights must total 10,000. Drafts must be complete at
commit, not at every intermediate insert. Two or more arms and at least one
metric are required.

**Alternative and cost.** A global lock would serialize unrelated teams.
Row locking and deferred checks permit parallel changes but require consistent
lock ordering. The migration role must be able to install btree_gist.

**Revisit when** edit contention or deferred checks become measurable.
Test concurrent starts with separate connections and a barrier, then check
that exactly one start commits. Test stale writes and rollback of the audit.

## 4. Event durability and late arrival

**Context.** A client may lose a response after commit and retry. An assigned
visitor may never see the treatment. Deliveries can arrive out of order.

**Choice.** Assignment logs nothing. A client sends an exposure only when
the treatment is seen. Validate each batch item; do not discard valid items
because a neighbor failed. At most 500 items. Use one multi-row INSERT with
ON CONFLICT DO NOTHING and RETURNING per event kind. Count returned rows as
accepted and valid non-inserts as duplicates. A repeated UUID within a batch
has one winner, the first valid occurrence. There is no cross-kind uniqueness
constraint.

The UUID is the identity. If a stored ID arrives again with a different user,
variant, time or amount, the stored row stays and the item is rejected as
event_id_conflict. Counting it as a duplicate would hide a client bug that loses
an event each time. A second query in the same transaction finds these, and it
runs only when a batch contains a duplicate. IDs are kept as long as the events
are, so there is no expiry after which an old retry would count twice. A batch is
either committed or absent. There is no pending state that a crash could leave behind.

Reject invalid UTF-8 and malformed JSON at the request boundary (400).
For decoded items reject NUL and unpaired surrogate escapes before binding.
No custom byte-level parser is needed. Check the nonnegative bigint range
before casting amounts. Keep original error indices. Sort valid inserts
by UUID in the actual INSERT source, breaking ties by input position. This
orders competing unique-index locks. On SQLSTATE 40P01 roll back and retry
the entire transaction with fresh reads and bounded backoff (at most three
attempts total). Never carry counts across attempts. Exhaustion returns 503.
Tests race the same batch in opposite orders on separate connections and check
one stored copy per UUID and accurate counts. A forced deadlock covers retry and
exhaustion separately, because sorting alone would hide that path.

Use a database statement timestamp for receipt. Compare client times to
that same timestamp, rejecting timestamps more than five minutes ahead.
Validate with database time in the insertion statement so a boundary case
cannot abort a whole batch. Store offset-aware times as timestamptz; send UTC.
Keep late events and use occurrence time for attribution. Flag observed
variants that differ from the recomputed variant, including unknown labels.
Recompute using the frozen layer and variant mapping and current traffic,
ignoring pause and stop for this check. A unit outside the layer or current
traffic gets a null expected variant, so the generated column flags it.
Traffic only increases: outside the current gate means never eligible.
Inside it does not prove eligibility before a ramp. Keep mismatches.

Reject exposures earlier than started_at minus five minutes. During pauses
accept events. After stop, accept exposures through stopped_at and conversions
through stopped_at plus attribution_seconds, inclusive. A stopped report can
still change. The individual first-exposure window still controls attribution.
Read experiment configuration without an explicit row lock. An overlapping
stream of FOR SHARE readers can keep a pause waiting even when each batch
is short. Foreign keys still enforce referential integrity. At READ COMMITTED,
the insert checks lifecycle cutoffs against its statement snapshot. A racing
stop may commit later, so reporting checks cutoffs again. A concurrent ramp
can change eligibility between configuration read and insertion. Expected
variant records the mapping at that read, without claiming historical traffic.

### Which failures are retried

| Failure | Outcome known? | Who retries |
|---|---|---|
| Deadlock (40P01) | Yes, rolled back | The server, at most three attempts with random backoff |
| Connection lost, also during commit | **No** | The client, with the same event IDs. The server answers 503. |
| Lock, statement or pool timeout | Yes, rolled back | The client, after Retry-After |
| Invalid data, wrong state, constraint or schema error | Yes | Nobody. The answer is final. |

The server never repeats a transaction whose commit may have succeeded. For a batch
that would be safe, but the client has to handle a lost reply anyway, and two retry
loops would multiply each other. For a lifecycle command a repeat would be wrong: it
would fail on its own version. The client reads the experiment again and decides.

**Alternative and cost.** A background task or memory queue could lose an
acknowledged event on restart. Commit before responding. A database round
trip costs latency, and late arrivals can revise earlier reports. Partitioning
by receipt time would require that partition key in a unique constraint,
allowing a retried UUID to be stored in another partition.

**Revisit when** sustained write pressure or independent consumers justify
a durable log such as Kafka. Require durable acknowledgement, replay,
consumer deduplication and lag monitoring before changing the contract.

## 5. Reporting and inference

**Context.** A fixed-horizon test needs its size chosen before it starts, or people
stop when the result looks good. Counting events overweights repeat visitors. An inner join to
purchases removes the people who bought nothing and inflates conversion.

**Choice.** `GET /v1/sample-size` sizes a test for the smallest lift worth finding, at
5% significance and 80% power, using the same pooled test as the report. The
dashboard will not create a draft without it.

Then read one consistent database snapshot. For each experiment:

1. Group exposures by unit. Count and exclude units that saw more than one
   distinct variant. Track mismatch counts independently. Flag an unknown
   observed arm as untrustworthy rather than silently treating it as control.
2. Take the first remaining exposure by occurred_at, then event_id. Use the
   observed arm. Join conversions by experiment and unit with a LEFT JOIN.
   Put the attribution bounds in the join, not the WHERE clause. Include both
   endpoints of the interval from first exposure to first exposure plus the
   configured duration.
3. Reduce each unit to a binary conversion indicator and total revenue in
   integer minor units. No matching purchase means zero for both. Cast before
   squaring money values to prevent bigint overflow. Include all configured
   arms, even when empty. Return only n, sum and sum of squares per arm,
   plus diagnostic counts. No user-level rows leave SQL.
4. Compare each treatment with control. For conversion use a pooled
   two-proportion z-test and an unpooled 95% interval for the difference.
   For revenue use Welch's t-test and its 95% interval. Use independent-arm
   delta-method intervals for relative lift. Return null and a reason for
   a zero or poorly estimated control mean. Require at least ten conversions
   and ten nonconversions in each arm for the z-test and its interval.
   For relative effects screen precision on the combined sample for each
   pair, projected to the control size. Require 25 expected buyers for
   conversion or a pooled revenue mean above five projected standard
   errors. Apply the delta method to the log ratio and transform back.
   See STATISTICS.md for measured selection effects. Insufficient
   samples, degenerate comparison variance and nonfinite results get
   explicit reasons, never NaN.
   Apply Holm correction within each metric across treatment comparisons.
5. Run a chi-square goodness-of-fit check against configured weights. Report
   insufficient data if any expected count is below five. Flag p < 0.001 as
   sample ratio mismatch. The UI must show the warning before any lift.
   Label results preliminary until eligible units reach the planned sample
   size. A fixed-horizon design does not justify stopping on the first small
   p-value. Do not interpret a preliminary estimate as a winner.

**Alternative and cost.** Pulling raw data into Python increases memory and
privacy exposure. Aggregates cannot answer arbitrary retrospective questions.
The simple fixed-horizon design also leaves late conversion windows open.
A zero control mean can still support an absolute comparison when variance
permits it, but not relative lift.

**Revisit when** late events materially change decisions or stakeholders need
continuous monitoring. Consider a maturity cutoff and a separately approved
sequential design. Validate against raw SciPy fixtures, seeded A/A and
planted-effect simulations, and deliberately broken and healthy splits.
See [simulation evidence](STATISTICS.md) for conditional coverage and caveats.

### How the report is read

**Context.** The first version sorted every event. It took 32.0 s for five million
exposures, more than three times its own 10 second limit.

**Choice.** Both event indexes start with (experiment, unit), so the query
reads the two tables in unit order and merges them. Two settings apply to that
transaction only. `plan_cache_mode = force_custom_plan` stops PostgreSQL from
switching to a generic plan after five uses, which nearly doubled the time.
`enable_sort = off` keeps the planner on the index order, because it cannot
estimate how few groups remain at the end.

**Alternatives.** Byte-order unit IDs saved about 12%, too little to justify
rebuilding both indexes. More `work_mem` did not help. A per-user summary table
would be faster still, but every exposure would then update a row, and events
near a stop would need correcting after the fact.

**Cost.** Time still grows with the number of events. See the
[supported size](PERFORMANCE.md).

**Past that size,** `pipelines/spark_report.py` computes the same totals from raw
event files. It returns the same columns as the SQL query, one function turns
either into a report, and both are held to the same independent calculation. Each run
recomputes everything and replaces its output, so late events are included and a
second run changes nothing. Spark deletes the old output before it writes the new
one, so a reader should wait for the `_SUCCESS` file.

Spark is not worth its startup time and cluster for experiments PostgreSQL can
handle. It lives in this repository rather than its own because it shares the
report code and the oracle test.

**Revisit when** experiments of that size are routine. Then schedule the job, store
its totals and let the API serve them.

## 6. Admission control

**Context.** Pausing an experiment is the emergency stop. It must work while
ingestion is overloaded or under attack. Synchronous routes share about 40
worker threads, so batches that wait inside a route can use up all of them.

**Choice.** Decide in ASGI middleware before a batch occupies a route worker.
A new key can still use a worker for its lookup. Two batches run
at once per process. Up to 32 more wait at most 250 ms on the event loop, which
costs memory but no thread. Everything else gets 503 with Retry-After. A key
that was valid in the last minute goes straight to that queue. Any other key
first needs one of two lookup slots, so a flood of invalid keys competes only
with itself. This memory picks a queue and never grants access: the route still
checks every key in PostgreSQL.

The one-minute expiry limits how long a key qualifies for the faster queue.
It does not bound the number of entries in memory. The process removes an
expired entry when that key returns, not on a timer. High key churn would
warrant a bounded cache and a test for eviction.

**Alternative and cost.** A semaphore in the route was the first version and
starved pauses. Refusing instantly was the second, and it turned away batches
while the process was mostly idle. Limits are per process, and a brand new key can
be refused once during a flood.

**Reports.** A report holds a connection for up to ten seconds. Thirty at once took
every connection and assignment failed. Now two run per process and the next gets
`503 report-busy` at once.

**Request bodies.** Each request may hold 64 KiB. Anything beyond that comes out of a
budget per process: 16 MiB for keys proven in the last minute, 4 MiB for everyone else.
A body has ten seconds to arrive. A pause is tiny, so it always fits. Without this,
slow uploads that never finish could grow memory without limit, and they need no key.

**The path.** Admission reads the same `scope["path"]` that the router matches.
`request.url` is rebuilt from the Host header, which the client controls.

**Revisit when** a gateway in front of the service can authenticate and limit
clients.

## 7. Several instances, one truth

**Context.** Any instance may receive any request. If each remembers the
configuration for a few seconds, two of them can give one user different answers,
and a paused experiment keeps running wherever the pause did not arrive.

**Choice.** Every assignment reads the key and the configuration version from
PostgreSQL, in one statement. An instance reuses a configuration it has parsed
only if that version is still current.

```mermaid
sequenceDiagram
  participant O as Operator
  participant A as Instance A
  participant P as PostgreSQL
  participant B as Instance B
  O->>A: pause, version 3
  A->>P: update to version 4, write audit row, commit
  P-->>A: committed
  A-->>O: 200, paused
  Note over B: still remembers version 3
  B->>P: key valid? which version?
  P-->>B: yes, version 4
  B->>P: read the configuration
  B-->>B: not_running
```

**The contract.** Once a pause is acknowledged, no request that starts afterwards is
assigned, on any instance. A request already in progress may still finish. A client
that stores its own copy of an assignment is outside this promise, and so is an
exposure it sends later: events are accepted during a pause.

**Alternative and cost.** The original specification asked for a five-second cache
and a documented delay. With two processes, 113 of 113 requests after an acknowledged
pause were still assigned, and an emergency stop is the wrong place for a delay.
LISTEN/NOTIFY or a shared cache would be faster to read but can miss a message. The
cost of the choice is that assignment needs the database, which it already did to
check the key. If PostgreSQL is down, assignment answers 503 rather than guess.

**What is still per process:** rate limits, batch slots, report slots, the body
budget and the metrics. Two instances allow twice as much. Each keeps up to 15
connections, so PostgreSQL's default limit of 100 allows six instances with
room for an operator. Use a connection pooler beyond that.

**Revisit when** the version read becomes the bottleneck.

## 8. Operations and access

**Context.** Operators must distinguish an unavailable database from a dead
process and diagnose errors without putting identifiers in telemetry.

**Choice.** The first key comes from the offline scripts/bootstrap_admin.py command. Under an
exclusive bootstrap lock (SHARE ROW EXCLUSIVE on api_keys), refuse if an
admin key already exists, even a revoked one. Generate
one high-entropy key, commit only its digest, then print the key once to
a trusted terminal. No endpoint, logs or plaintext recovery. The script
writes to stdout; the operator must keep it off shared consoles and CI. If delivery
fails after commit, use a separate privileged revocation and rotation
procedure rather than issuing a second first key.

Protected application routes check their keys in PostgreSQL. New checks reject revoked keys.
A batch that passed the check just before a revocation still commits as a whole. The
next request fails with 401 and stores nothing. To rotate, issue the new key, switch
the clients, then revoke the old one. Retries keep their event IDs, so a batch sent
once with each key is stored once.

Store only digests of high-entropy API keys. Check revocation and scope,
then use an in-process token bucket per key. Limits are per instance, not
global. Use a server-generated request ID and JSON logs with the instance, process,
route name, status, duration and error code. Never log bodies, raw unit IDs or
credentials.
Prometheus labels use bounded route names, status classes and reason codes.
Expose request latency, rejection counts, mismatch counts and database
failures. Liveness does no database I/O. Readiness probes PostgreSQL with a
short timeout. Dash reads the API, not tables.

`/metrics` needs an admin key, which cannot be checked while the database is down.
That is when metrics matter most, so the key of the last successful scrape keeps
working on that process when the lookup fails. This fallback cannot verify a
revocation until a lookup succeeds again.

The console has no login. Compose publishes it on loopback only. The Host
header check is not authentication. Keep it on an isolated local host. The demo refuses to write synthetic data into a
database whose name does not contain "demo".

**Alternative and cost.** A shared rate limiter adds a dependency and an outage
mode. Local limits allow a higher total rate with more instances. The readiness
check measures storage access, not correctness of every query.

**Revisit when** multiple instances require a hard global limit.
Keep administrative and runtime database grants separate.

## 9. Retention and erasure

**Context.** Unit IDs can identify people. Append-only triggers currently
block even legitimate erasure. No purge path exists.

**Choice.** Before using real data, define a retention schedule covering
attribution, retry and reporting windows. Design a separately authorized
maintenance path for verified erasure requests and scheduled expiry. Use
a restricted maintenance role and a narrowly scoped deletion routine with
an explicit trigger exception, not a global trigger disable. Delete matching
exposures and conversions together, invalidate derived reports, and verify
the removal. Keep only non-identifying counts, authority and time in the
audit. Gate replays of erased events, expire backups on schedule and
reapply pending erasures before restoring access. Test the restore path.
The runtime role must never be able to invoke the exception.

**Alternative and cost.** Keeping everything preserves reproducibility but
retains identifiers indefinitely. Deletion changes historical results and
can reopen UUID deduplication; define a bounded replay policy before purge.

**Revisit when** retention obligations or retry horizons change. Until a
tested process exists, use synthetic data only.

## Approved decisions

UUIDs are unique per event type. Attribution includes both endpoints.
Planned size is a single total across eligible units. Holm runs per metric.
No drain interval. The statistical gates are calibrated on synthetic data only.
