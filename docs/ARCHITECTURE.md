# Experiment platform · architecture draft

**Review question:** Can the same shopper return tomorrow, see the same
variant, and have a delayed purchase counted once without losing everyone
who bought nothing?

This is a portfolio design, not a deployed service. The [schema](schema.sql),
[HTTP examples](API.md) and [file plan](FILE_TREE.md) are the review surface.
The earlier fixed-split demo is separate. There is no migration from it.

## 1. One service, one database

**Context.** Assignment needs a fast read path. Event acknowledgement needs
durability. The dashboard needs identical numbers to API clients.

**Choice.** FastAPI validates Pydantic v2 requests. SQLAlchemy 2.0 Core
manages PostgreSQL transactions; Alembic owns changes to the schema. Domain
functions have no database or web imports. Plain SQL computes sufficient
statistics; Python and SciPy perform inference. Dash calls HTTP only.

**Alternative and cost.** Splitting services now would add failure boundaries
without a measured bottleneck. One database makes transactions easy to reason
about but ties ingestion and report capacity together.

**Revisit when** measured report load competes with event writes. Profile
query plans and connection pressure before adding a read replica or rollups.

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
current version. The repository must also write snapshots for child-only
edits by advancing the parent version. The database does not authenticate
the contents of the snapshot.

Running and paused experiments occupy their range. PostgreSQL's btree_gist
exclusion constraint detects overlapping reservations even when starts race.
Map exclusion violations to 409. Stopped experiments release their ranges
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
has one winner, the first valid occurrence. Treat the UUID as the identity,
not the payload. There is no cross-kind uniqueness constraint.

Use a database statement timestamp for receipt. Compare client times to
that same timestamp, rejecting timestamps more than five minutes ahead.
Validate with database time in the insertion statement so a boundary case
cannot abort a whole batch. Store offset-aware times as timestamptz; send UTC.
Keep late events and use occurrence time for attribution. Flag observed
variants that differ from the recomputed variant, including unknown labels.
Recompute from the frozen layer and variant mapping, not the current pause
state. A null expected variant means no valid mapping. Do not drop mismatches
silently. Accept events during pauses. After stop, accept delayed events
that occurred by the stop time; a stopped report can still change.

**Alternative and cost.** A background task or memory queue could lose an
acknowledged event on restart. Commit before responding. A database round
trip costs latency, and late arrivals can revise earlier reports. Partitioning
by receipt time would require that partition key in a unique constraint,
allowing a retried UUID to be stored in another partition.

**Revisit when** sustained write pressure or independent consumers justify
a durable log such as Kafka. Require durable acknowledgement, replay,
consumer deduplication and lag monitoring before changing the contract.

## 5. Reporting and inference

**Context.** Counting events overweights repeat visitors. An inner join to
purchases removes the people who bought nothing and inflates conversion.

**Choice.** Read one consistent database snapshot. For each experiment:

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
   a zero or near-zero control mean. Proposed thresholds are 1e-9 for a
   rate and 0.01 minor units for revenue. Insufficient sample sizes, zero
   standard errors and nonfinite results get explicit reasons, never NaN.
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

## 6. Operations and access

**Context.** Operators must distinguish an unavailable database from a dead
process and diagnose errors without putting identifiers in telemetry.

**Choice.** Cache assignment configurations per process for five seconds
using a monotonic clock. Read the authoritative configuration for writes.
A pause can take up to five seconds to apply everywhere. Invalidate local
entries after commit. A short-lived stale entry can serve the old variant
during a handoff; see the approval question below.

Store only digests of high-entropy API keys. Check revocation and scope,
then use an in-process token bucket per key. Limits are per instance, not
global. Use a server-generated request ID and JSON logs with a route name,
status and duration. Never log bodies, raw unit IDs or credentials.
Prometheus labels use bounded route names, status classes and reason codes.
Expose request latency, rejection counts, mismatch counts and database
failures. Liveness does no database I/O. Readiness probes PostgreSQL with a
short timeout. Dash reads the API, not tables.

**Alternative and cost.** A shared cache or rate limiter adds a dependency
and outage mode. Local state is simpler but allows stale reads and a higher
aggregate rate across replicas. The readiness check measures storage access,
not correctness of every query.

**Revisit when** multiple instances require a hard global limit or a faster
pause. Measure cache lag and test readiness with the database unavailable.
Keep administrative and runtime database grants separate.

## Decisions for owner review

- **Layer handoff:** the database prevents overlapping active ranges, but a
  stale assignment cache can still serve a recently stopped configuration.
  To keep mutual exclusion at serving time, reserve a five-second drain
  interval before reusing an overlapping stopped range. Serialize start and
  stop in the same layer. This is a proposed operational policy, not a
  change to the exclusion constraint.
- **Replay identity:** one UUID namespace per event type, matching the two
  event tables. A global constraint across both types would require another
  registry or a different table design.
- **Reporting choices:** inclusive attribution cutoff, one planned size
  across eligible units, per-metric Holm correction, and the proposed
  near-zero thresholds above. The two arms in the example are not a limit.
- **Next phase:** assignment, tooling and CI only. No API implementation,
  migrations, dashboard or load claims in this blueprint.
