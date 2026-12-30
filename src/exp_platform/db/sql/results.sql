WITH config AS (
    SELECT id, started_at, stopped_at, attribution_seconds * interval '1 second' AS span
    FROM experiments WHERE experiment_key = :key
), history AS (
    SELECT x.unit_id, count(*) AS event_count, min(x.occurred_at) AS first_seen,
           min(x.observed_variant) AS arm,
           count(DISTINCT x.observed_variant) AS variants_seen,
           count(*) FILTER (WHERE x.variant_mismatch) AS mismatches
    FROM exposures x JOIN config e ON e.id = x.experiment_id
    WHERE x.occurred_at >= e.started_at - interval '5 minutes'
      AND (e.stopped_at IS NULL OR x.occurred_at <= e.stopped_at)
    GROUP BY x.unit_id
), classified AS (
    SELECT h.*, v.variant_key IS NULL AS unknown_arm
    FROM history h CROSS JOIN config e
    LEFT JOIN variants v ON v.experiment_id=e.id AND v.variant_key=h.arm
), population AS (
    SELECT count(*) AS exposed, coalesce(sum(event_count),0) AS events,
           count(*) FILTER (WHERE variants_seen > 1) AS multi,
           count(*) FILTER (WHERE variants_seen = 1 AND unknown_arm) AS unknown,
           coalesce(sum(mismatches),0) AS mismatches
    FROM classified
), per_user AS (
    SELECT h.arm, h.unit_id, h.first_seen + e.span >= :as_of AS pending,
           (count(c.event_id) > 0)::integer AS converted,
           coalesce(sum(c.amount_minor::numeric),0) AS revenue
    FROM classified h CROSS JOIN config e
    LEFT JOIN conversions c ON c.experiment_id = e.id AND c.unit_id = h.unit_id
      AND c.occurred_at >= h.first_seen
      AND c.occurred_at <= h.first_seen + e.span
      AND (e.stopped_at IS NULL OR c.occurred_at <= e.stopped_at + e.span)
    WHERE h.variants_seen = 1 AND NOT h.unknown_arm
    GROUP BY h.arm, h.unit_id, h.first_seen, e.span
), totals AS (
    SELECT arm, count(*) AS n, sum(converted) AS buyers,
           sum(revenue) AS total, sum(revenue * revenue) AS squares,
           count(*) FILTER (WHERE pending) AS pending
    FROM per_user GROUP BY arm
)
SELECT v.variant_key, p.*, coalesce(t.n,0) AS n, coalesce(t.buyers,0) AS buyers,
       coalesce(t.total,0) AS total, coalesce(t.squares,0) AS squares,
       coalesce(t.pending,0) AS pending
FROM config e JOIN variants v ON v.experiment_id=e.id
CROSS JOIN population p LEFT JOIN totals t ON t.arm=v.variant_key
ORDER BY v.position
