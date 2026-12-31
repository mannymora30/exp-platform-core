# Fifteen questions to answer out loud

The hardest questions a reviewer could ask about this code. Each names the file
or test that holds the evidence. The answers are left out on purpose.

1. Why three hashes instead of one? What breaks if traffic and variant share a
   bucket? `domain/assignment.py`, `test_assignment_properties.py`
2. Why may traffic rise but never fall, and why can weights never change after
   the start? `domain/lifecycle.py`, `test_frozen_fields_and_ramps`
3. Why put a length in front of each hash input?
   `test_salt_and_unit_boundaries_are_unambiguous`
4. PostgreSQL already prevents overlapping ranges. Why also lock the layer?
   `db/repositories.py`, `test_pause_resume_vs_overlapping_start`
5. Why did pausing deadlock when the range did not change?
   `docs/FAILURES.md`, `test_reservation_lock_order`
6. Why does ingestion read the experiment without locking it, and what race does
   that leave open? `api/routes/events.py`, `sql/results.sql`
7. Why sort a batch by event ID before inserting it?
   `test_opposite_order`, `test_real_deadlock_replay`
8. A client never receives the reply to a batch. What does it do, and why is
   that safe? `test_crash_and_lost_response`
9. Why must users who bought nothing stay in the calculation? `sql/results.sql`,
   `test_hand`
10. Why is a sample ratio mismatch worse than a wide interval? `domain/statistics.py`,
    `test_quality_denominator`
11. Why a pooled variance for the p-value and an unpooled one for the interval?
    `domain/statistics.py`, `test_rate`
12. The report was fast five times and then took twice as long. Why?
    `db/results.py`, `test_repeated_reports_never_use_a_generic_plan`
13. Why refuse a batch in middleware rather than with a semaphore in the route?
    `api/admission.py`, `test_pause_under_pressure`
14. Caching API keys makes assignment much faster. Why was it rejected?
    `benchmarks/variants.py`, `docs/PERFORMANCE.md`
15. What fails first at ten times the load, and what would you change?
    `docs/PERFORMANCE.md`, `pipelines/spark_report.py`
