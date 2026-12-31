# Reading an experiment report

Check warnings first. A clean split cannot rule out bias from exclusions.
The ratio check uses eligible users only. More than 1% excluded, any
unknown arm, mismatched events or open windows all warrant investigation.
Preliminary is a sample-size flag. It does not imply conversions have matured.

One repeatable-read snapshot supplies configuration, time and population.
Count users once, even when they buy twice. Retain zeros. SQL computes
sum of squared user totals, not squared transactions. Python subtracts
integer products before division. Conversion uses a pooled null test and
unpooled difference interval. Revenue uses Welch. Arm intervals use Wilson
or Student t. Comparisons use pointwise 95% intervals and Holm-adjusted
p-values per metric, reserving family slots for unavailable tests.

## How many users?

`domain/planning.py` sizes a test for 5% significance and 80% power with the same pooled
test the report uses. With several treatments it splits the 5% between them, the
strictest step Holm can take. `test_planning.py` does not trust the formula: it
simulates 4,000 experiments of the planned size for three settings, analyzes them with
the report's own code, and requires 78% to 83% of them to find the lift.

One in five well-planned tests still misses a real effect. That is what 80% power means.

## Why screen precision across both arms?

Run `python -m pytest -qs tests/statistical/test_simulations.py`. In each
coverage fixture the treatment has twice the sample and a 20% true lift.
Selecting on control alone favors unexpectedly high controls. With 22,000
control users at 0.1% conversion, only 605 of 2,000 relative intervals
appeared and 0.9074380165289256 covered the truth. For skewed revenue at
320 controls the corresponding figures were 349 and 0.8595988538681948.

Instead estimate the expected number of successes at control size using
the combined rate. Require at least 25. For revenue use the combined mean
and sample variance, requiring a mean above five standard errors at
control size. The same two scenarios yielded 993 and 378 intervals with
coverage 0.9587109768378651 and 0.9523809523809523. The paired simulations
use the same seed and draws. Suppression and Monte Carlo standard errors
are printed for each case. The absolute rate test still needs at least
ten successes and failures per arm. The log-ratio delta interval needs
positive means. Neither screening rule guarantees coverage for effects
far from the simulated lift, sparse controls or heavier tails. A high
treatment mean can hide an imprecise control. Inspect sample sizes.

## Why wait for the planned horizon?

Across 1,000 synthetic null experiments per metric, a single final look
flagged 5.7% for conversion and 5.2% for revenue. Checking the same data
ten times and accepting any positive test flagged 20% and 18.6%.
Holm controls multiple treatments within a metric, not repeated looks.
The ratio alarm triggered in 0 of 1,000 balanced trials and all 1,000
55/45 trials with 10,000 users and a 50/50 target. These finite trials
do not establish zero false alarms.

## Revenue warning and quality

Run python scripts/revenue_check.py and then repeat with --holdout.
For 5% buyers and lognormal sigma 1.5, the training runs at 100, 500,
1200 and 2500 expected control buyers covered 90.05%, 93.3%, 94% and
94.8%. Use 1000 observed buyers per arm as a caution threshold between
500 and 1200. Three different seeds and distributions in the holdout
covered 95.1%, 95.2% and 95%. The first still warns. This is deliberately
conservative and cannot guarantee nominal coverage for heavier tails.
No interval was widened. Quality fails on SRM failure, more than 1%
excluded users or more than 1% mismatched exposure events. A clean flag
with insufficient data means no detected failure. Check maturity separately.

Every check above looks at exposed users. If exposures get lost for all variants alike,
the split stays healthy and the lift is measured on whoever is left. The report
therefore also counts buyers without an exposure and warns above 1% of buyers. It is a
warning, not a failure: a client may record purchases of users who are not in the test.
Lost exposures of users who bought nothing leave no trace at all.
