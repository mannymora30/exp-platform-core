# HTTP contract

Operational endpoints are outside OpenAPI.
The live schema is at /openapi.json and the interactive reference at /docs.
Examples are illustrative, not captured responses. JSON is UTF-8. All IDs
are synthetic. The service issues a request ID on every response. Use a
bearer API key; no key appears in examples. Admin manages layers and
experiments and reads results. Ingest handles assignments and events.
Health probes are unauthenticated; metrics are restricted to internal
scrapes. Times are RFC 3339 with an offset, returned in UTC.

## 1. Create a layer and draft

```http
POST /v1/layers
Content-Type: application/json

{"key":"search","salt":"search-2026"}
```

```http
HTTP/1.1 201 Created
Content-Type: application/json

{"key":"search","salt":"search-2026"}
```

```http
POST /v1/experiments
Content-Type: application/json

{
  "key":"ranking-v1","layer":"search","salt":"ranking-2026",
  "bucket_range":{"start":0,"end_exclusive":6000},"traffic_bps":1000,
  "variants":[{"key":"control","weight_bps":5000},{"key":"new","weight_bps":5000}],
  "metrics":["conversion_rate","revenue_per_user"],
  "planned_sample_size":1000,"attribution_seconds":86400,"currency":"USD"
}
```

```http
HTTP/1.1 201 Created
Location: /v1/experiments/ranking-v1
Content-Type: application/json

{"key":"ranking-v1","state":"draft","version":1}
```

Supply 2–20 variants. The first arm is the control. Array order defines the cumulative weights.
Identifiers are lowercase ASCII slugs, up to 64 characters, starting with a
letter. Salts are nonsecret, immutable after first start, and unique within
their namespace. One metric or both may be selected.

## 2. Read and change configuration

```http
GET /v1/experiments?limit=20

HTTP/1.1 200 OK
Content-Type: application/json

{"items":[{"key":"ranking-v1","state":"draft","version":1}],"next_cursor":null}
```

Use the opaque next cursor in the next request. Sort by ascending immutable
database ID. Default limit 20, maximum 100. A null cursor ends the list.

```http
GET /v1/experiments/ranking-v1

HTTP/1.1 200 OK
Content-Type: application/json

{
  "key":"ranking-v1","state":"draft","version":1,"layer":"search","salt":"ranking-2026",
  "bucket_range":{"start":0,"end_exclusive":6000},"traffic_bps":1000,
  "variants":[{"key":"control","weight_bps":5000},{"key":"new","weight_bps":5000}],
  "metrics":["conversion_rate","revenue_per_user"],
  "planned_sample_size":1000,"attribution_seconds":86400,"currency":"USD",
  "started_at":null,"stopped_at":null
}
```

Every write below requires the current version. PATCH replaces supplied
fields, including entire arrays, and leaves omitted fields unchanged. After
first start, PATCH accepts only a strict increase in traffic. State changes
are separate actions, each returning the new version. Start also resumes a
paused experiment; stop is final.

```http
POST /v1/experiments/ranking-v1/start
Content-Type: application/json

{"version":1}

HTTP/1.1 200 OK
Content-Type: application/json

{"key":"ranking-v1","state":"running","version":2}
```

```http
PATCH /v1/experiments/ranking-v1
Content-Type: application/json

{"version":2,"traffic_bps":3000}

HTTP/1.1 200 OK
Content-Type: application/json

{"key":"ranking-v1","state":"running","version":3}
```

```http
POST /v1/experiments/ranking-v1/pause
Content-Type: application/json

{"version":3}

HTTP/1.1 200 OK
Content-Type: application/json

{"key":"ranking-v1","state":"paused","version":4}
```

```http
POST /v1/experiments/ranking-v1/stop
Content-Type: application/json

{"version":4}

HTTP/1.1 200 OK
Content-Type: application/json

{"key":"ranking-v1","state":"stopped","version":5}
```

## 3. Assign without writing

The unit ID is an opaque, nonempty UTF-8 string of up to 256 bytes. Supply
1–50 distinct experiment keys. Results preserve request order. A
missing experiment returns 404 for the request. Check state first, then
layer, then traffic. A null variant always carries a reason.

```http
POST /v1/assignments
Content-Type: application/json

{"unit_id":"visitor-11","experiments":["ranking-v1","checkout-v1"]}

HTTP/1.1 200 OK
Content-Type: application/json

{"assignments":[
  {"experiment":"ranking-v1","version":3,"reason":"assigned","variant":"new"},
  {"experiment":"checkout-v1","version":4,"reason":"not_running","variant":null}
]}
```

The other reasons are `not_in_layer_range` and `not_in_traffic`. No assignment
creates an exposure. This example uses ranking-v1 at running version 3
and a separate paused checkout-v1 at version 4. With the salts in section 1,
visitor-11 has layer, traffic and variant buckets (3104, 818, 6021); it
qualifies for new. Visitor-119 has (3451, 169, 3987) and qualifies for control.
Visitor-17 has (12, 9033, 8045) and returns not_in_traffic at 3000 bps.

## 4. Ingest events

Each envelope contains 1–500 items. Invalid envelopes fail with 422. A valid
envelope may contain invalid items: report each rejection using its zero-based
index. A successful response accounts for every item and is sent after commit.
An unknown or mismatched observed variant is retained if syntactically valid.
Mismatch counts apply only to newly accepted rows. Retry with the original UUID
and payload. UUID uniqueness is global within each event kind.
Process valid items in ascending event_id order, preserving original error
indices. On SQLSTATE 40P01, roll back and retry the whole transaction at
most twice. Return 503 without success counts if retries are exhausted.

A body with invalid UTF-8 or malformed JSON fails as a request (400).
For decoded items reject NUL and unpaired surrogate escapes as invalid
text, or amounts outside 0–9223372036854775807. Use stable reasons
invalid_text or invalid_amount. Invalid items do not block valid siblings.
A unit outside the layer or current traffic has no expected
variant: store the exposure and count it as a mismatch.

```http
POST /v1/exposures:batch
Content-Type: application/json

{"items":[
  {"event_id":"00000000-0000-4000-8000-000000000011","experiment":"ranking-v1","unit_id":"visitor-11","variant":"new","occurred_at":"2026-01-02T11:00:00Z"},
  {"event_id":"00000000-0000-4000-8000-000000000011","experiment":"ranking-v1","unit_id":"visitor-11","variant":"new","occurred_at":"2026-01-02T11:00:00Z"},
  {"event_id":"00000000-0000-4000-8000-000000000012","experiment":"ranking-v1","unit_id":"visitor-119","variant":"control","occurred_at":"2026-01-02T12:06:00Z"}
]}

HTTP/1.1 200 OK
Content-Type: application/json

{"accepted":1,"duplicate":1,"rejected":1,"variant_mismatches":0,
 "errors":[{"index":2,"reason":"future_timestamp"}]}
```

Assume ranking-v1 started at 10:00 UTC on January 2 and the server
received both batches at 12:00 UTC. A timestamp exactly
five minutes ahead is allowed. Use server receipt time, not the client clock.

```http
POST /v1/conversions:batch
Content-Type: application/json

{"items":[{"event_id":"00000000-0000-4000-8000-000000000021","experiment":"ranking-v1",
 "unit_id":"visitor-11","amount_minor":2599,"currency":"USD","occurred_at":"2026-01-02T11:30:00Z"}]}

HTTP/1.1 200 OK
Content-Type: application/json

{"accepted":1,"duplicate":0,"rejected":0,"errors":[]}
```

Amounts are nonnegative integer minor units. Wrong currency, missing fields,
unknown experiments and draft experiments are item-level rejections.
Paused experiments accept events. Reject exposures before started_at minus
five minutes (before_start). At stop, use inclusive occurrence cutoffs:
stopped_at for exposures and stopped_at + attribution_seconds for conversions.
Reject later items as after_cutoff. Receipt may be later; attribution still
requires a qualifying first exposure and its own inclusive window.

## 5. Inspect results

```http
GET /v1/experiments/ranking-v1/results

HTTP/1.1 200 OK
Content-Type: application/json

{
  "experiment": "ranking-v1",
  "version": 3,
  "as_of": "2026-01-04T00:00:00Z",
  "preliminary": true,
  "trustworthy": true,
  "planned_sample_size": 1000,
  "exposed_units": 2,
  "eligible_units": 2,
  "excluded_multi_variant": 0,
  "excluded_unknown": 0,
  "variant_mismatches": 0,
  "open_windows": 0,
  "buyers_without_exposure": 0,
  "currency": "USD",
  "warnings": [
    "few_buyers_revenue_interval",
    "sample_size_not_reached",
    "insufficient_data"
  ],
  "srm": {
    "status": "insufficient_data",
    "p_value": null,
    "reason": "expected_count_below_5"
  },
  "metrics": [
    {
      "key": "conversion_rate",
      "arms": [
        {
          "key": "control",
          "n": 1,
          "mean": null,
          "ci": null
        },
        {
          "key": "new",
          "n": 1,
          "mean": null,
          "ci": null
        }
      ],
      "comparisons": [
        {
          "treatment": "new",
          "status": "insufficient_data",
          "reason": "too_few_units",
          "statistic": null,
          "p_value": null,
          "adjusted_p_value": null,
          "difference": null,
          "absolute_ci": null,
          "relative_lift": null,
          "relative_ci": null,
          "relative_reason": null
        }
      ]
    },
    {
      "key": "revenue_per_user",
      "arms": [
        {
          "key": "control",
          "n": 1,
          "mean": null,
          "ci": null
        },
        {
          "key": "new",
          "n": 1,
          "mean": null,
          "ci": null
        }
      ],
      "comparisons": [
        {
          "treatment": "new",
          "status": "insufficient_data",
          "reason": "too_few_units",
          "statistic": null,
          "p_value": null,
          "adjusted_p_value": null,
          "difference": null,
          "absolute_ci": null,
          "relative_lift": null,
          "relative_ci": null,
          "relative_reason": null
        }
      ]
    }
  ]
}
```

This synthetic two-user example has closed windows. The first arm is
control. Arm sample sizes apply to each comparison against that arm.
Money uses the currency's minor unit. Rates and lifts are fractions.
**Data quality and decision readiness are separate.** In the example above,
`trustworthy` is true even though there are only two eligible users. It means
none of the three blocking checks fired. It does not mean the test is finished
or that a treatment won.

| Check | What to look for |
|---|---|
| Data quality | `trustworthy` is false on a sample ratio mismatch, more than 1% excluded users, or more than 1% mismatched exposure events. |
| Sample size | `preliminary` is true until the planned number of eligible users is reached. |
| Maturity | Check that the experiment is stopped and `open_windows` is zero. |
| Inference | Check each comparison's status. A null arm mean means there was no usable interval. Read warnings before interpreting estimates. |

The [dashboard](../dashboard/ui.py) separates these checks. A clean split
cannot detect every tracking problem. `buyers_without_exposure` counts users
with a purchase but no qualifying exposure. Above 1% of buyers it raises a
warning, not a failure: some buyers may never have been in the experiment.
See [statistics](STATISTICS.md) for thresholds and limitations.

### Plan the size first

```http
GET /v1/sample-size?baseline_rate=0.1&relative_lift=0.2&variants=2

HTTP/1.1 200 OK
Content-Type: application/json

{"baseline_rate":0.1,"relative_lift":0.2,"variants":2,"users_per_variant":3841,
 "planned_sample_size":7682,"alpha":0.05,"power":0.8}
```

Use `planned_sample_size` when you create the draft. It covers conversion rate with an
equal split. Revenue varies more and needs more users. A rate and lift that no test
can separate return 422 `invalid-plan`.

## 6. Operational endpoints and errors

```http
GET /healthz

HTTP/1.1 200 OK
Content-Type: application/json

{"status":"alive"}
```

```http
GET /readyz

HTTP/1.1 200 OK
Content-Type: application/json

{"status":"ready"}
```

```http
GET /metrics

HTTP/1.1 200 OK
Content-Type: text/plain; version=0.0.4; charset=utf-8

# TYPE experiment_request_seconds_count counter
experiment_request_seconds_count{route="/v1/assignments",status="2xx"} 1
```

```http
HTTP/1.1 409 Conflict
Content-Type: application/problem+json

{"type":"urn:exp-platform:version-conflict","title":"Conflict","status":409,
 "request_id":"req-01","current_version":3}
```

All request-level errors follow RFC 9457. Bodies over 1 MiB return 413.
A body that takes longer than 10 seconds to arrive returns 408 (`body-timeout`).
Unexpected database errors return 500 with a request ID, not SQL details. Malformed JSON or invalid UTF-8
returns 400. Valid JSON that fails field validation returns 422. Return 401 for absent or invalid
keys, 403 for a wrong scope, 404 for unknown resources, 409 for version,
overlap or transition conflicts, 422 for invalid requests, 429 with
Retry-After for rate limits and 503 for unavailable storage. No exception
details, request bodies, raw unit IDs or API keys in error messages.

### Timestamp and retry details

Supply RFC 3339 timestamps with a numeric offset or Z and at most six
fractional digits. Invalid items retain their original index. The first
valid occurrence of an event UUID wins within a batch. A replay is
validated again against current lifecycle cutoffs, so a previously
accepted item outside a newly applied stop cutoff can be rejected.
No counts are returned for a transaction that fails to commit.

If an ID is already stored for a different user, variant, time or amount, the stored
event stays and the item is rejected as `event_id_conflict`. The client is reusing IDs.
In every answer, accepted + duplicate + rejected equals the number of items sent.

### Which 503 is it?

| `type` ends with | Meaning | What to do |
|---|---|---|
| `ingest-busy` | The process is at its batch limit. Nothing was stored. | Wait for `Retry-After`, add jitter, resend the same event IDs. |
| `server-busy` | Too many large or unfinished uploads. | The same. |
| `report-busy` | Two reports already run on this instance. | Wait for `Retry-After`. |
| `report-timeout` | This report passed the 10 second statement limit. | Do not retry in a loop. See [the supported size](PERFORMANCE.md). |
| `storage-unavailable` | PostgreSQL is unreachable, out of connections or waited too long for a lock. | Retry with backoff. Check `/readyz`. |
