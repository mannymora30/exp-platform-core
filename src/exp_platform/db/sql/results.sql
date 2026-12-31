-- One row per (multi, arm). Both indexes start with (experiment_id, unit_id), so
-- the two tables are read in unit order and merged without sorting raw events.
WITH history AS (
    SELECT x.unit_id, count(*) AS events, min(x.occurred_at) AS first_seen,
           min(x.observed_variant) AS arm,
           min(x.observed_variant) <> max(x.observed_variant) AS multi,
           count(*) FILTER (WHERE x.variant_mismatch) AS mismatches
    FROM exposures x
    WHERE x.experiment_id = :id
      AND x.occurred_at >= CAST(:started_at AS timestamptz) - interval '5 minutes'
      AND x.occurred_at <= coalesce(CAST(:stopped_at AS timestamptz), 'infinity')
    GROUP BY x.unit_id
), units AS (
    -- history has one row per unit, so min() only carries its values through.
    SELECT h.unit_id, min(h.arm) AS arm, bool_or(h.multi) AS multi,
           min(h.events) AS events, min(h.mismatches) AS mismatches,
           min(h.first_seen) AS first_seen,
           count(c.amount_minor) AS all_purchases,
           count(c.amount_minor) FILTER (WHERE w.attributed) AS purchases,
           sum(c.amount_minor) FILTER (WHERE w.attributed) AS revenue
    FROM history h
    -- LEFT JOIN keeps units that bought nothing. They count as zeros.
    LEFT JOIN conversions c ON c.unit_id = h.unit_id AND c.experiment_id = :id
      -- Always true. It keeps PostgreSQL from swapping the sides, which loses the
      -- order by unit and spills 200 MB to disk at five million exposures.
      AND (h.first_seen IS NOT NULL OR c.occurred_at IS NULL)
    CROSS JOIN LATERAL (
        SELECT c.occurred_at >= h.first_seen
           AND c.occurred_at <= h.first_seen + CAST(:span AS interval)
           AND c.occurred_at <= coalesce(CAST(:stopped_at AS timestamptz), 'infinity')
                                + CAST(:span AS interval) AS attributed
    ) w
    GROUP BY h.unit_id
)
SELECT multi, arm, count(*) AS n, sum(events) AS events, sum(mismatches) AS mismatches,
       count(*) FILTER (WHERE purchases > 0) AS buyers,
       count(*) FILTER (WHERE all_purchases > 0) AS known_buyers,
       coalesce(sum(revenue), 0) AS total,
       coalesce(sum(revenue * revenue), 0) AS squares,
       count(*) FILTER (
           WHERE first_seen + CAST(:span AS interval) >= CAST(:as_of AS timestamptz)
       ) AS pending
FROM units GROUP BY multi, arm
