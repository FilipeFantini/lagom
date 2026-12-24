# ADR-0065 — The endurance study: a year judged whole, every day

- **Status:** Accepted
- **Date:** 2026-12-24
- **Decided by:** the operator, in conversation on 2026-12-24: the Endurance page opens with
  what a year of data says, from a mock-up on 24 cities they approved. The way it is computed
  is the architect's proposal, recorded here.
- **Amends:** [ADR-0057](0057-outdoor-endurance-monitor.md), decision 6: the frozen,
  incrementally fitted PCA, its `fit_id`, its promotion gate and its drift metric.

## Context and problem

The Atlas shows the next 48 hours of each city. It says nothing about the year of history the
project loaded, and nothing answers the hypotheses H1 to H5 of
[#172](https://github.com/FilipeFantini/lagom/issues/172).

ADR-0057 designed model C (the variables reduced by principal component analysis, PCA) to serve
live recommendations: a fit frozen under an id, promoted by a gate, and watched for drift. The
amendment of 2026-12-13 left model C one use, the page that compares A, B and C. No
recommendation comes from it.

## Requirements and constraints

- Every number on the page is reproducible and reconciles with gold.
- One run slot, 1.5 GiB a run, no new resident process.
- About 1.8 million hours a year for 203 cities, judged by the engine of
  [ADR-0058](0058-the-endurance-rule-set.md), not by a copy of its rules in SQL.

## Decision

1. **One daily job, `endurance_study`,** at 05:05 UTC: after the history loads, before the 06:00
   `usgs` run whose dashboards show the result.
2. **Whole, not incremental.** It judges the last 365 days of `fct_conditions_hourly` for models
   A and B and both sports, and replaces its two tables in one transaction. 365 days give each
   month one weight.
3. **Two tables of counts,** never shares, so a reader can add cities or months correctly:
   - `endurance_study_profile`: by city, sport, local month and local hour, the hours each model
     approved, the hours B restricted, and by which cause;
   - `endurance_study_reduction`: by city and number of components, how often C gives B's level.
     Model A is the row with 0 components.
4. **The PCA is fitted in the same run** on nine months and tested on March, July and November,
   over all cities. The window and `rule_version` on each row reproduce it. There is no `fit_id`,
   gate or drift metric. If C is ever used to recommend, ADR-0057's decision 6 returns.
5. **The check that C is B when nothing is dropped** (ADR-0057, decision 6) is a dbt test on the
   real rows: with every component, at least 99.9 % of the levels are the same.

## Alternatives considered

- **Keep each hour's verdict** (about 3.6 million rows a year). Nothing reads them one by one, and
  the engine gives them again. The forecasts' verdicts are still kept (ADR-0058, decision 9).
- **Judge only what the history loaded,** as `fct_conditions_hourly` is built. It saves minutes a
  day and adds state: a change of rule would leave old and new verdicts in one count.
- **The frozen fit of ADR-0057.** It protects recommendations nobody makes from model C.

## Consequences

**Positive.** A change of rule or of the study's code corrects the whole year on the next run. A
failed run leaves yesterday's tables.

**Negative.**

- The same year is judged again every day, mostly to the same result. It holds the run slot for
  minutes; the job's stop is an hour. At production size (199 synthetic cities, 1.74 million
  hours, 2026-12-24) it took 90 seconds and 662 MiB on a Mac. The
  first run in prod (203 cities, 1.78 million hours, 2026-12-24) took 5 minutes and 33 seconds
  and peaked at 986 MiB.
- The three test months stand for the year. A result that depends on another month is not seen.
- The history is the weather model's own value for each hour, not a station's observation.
  Agreement with model B is not proof of safety (ADR-0057).

## Risks, cost, and reversal

- **Cost:** no resident memory. The two tables are about 120,000 and 3,300 rows, replaced daily;
  the replaced files leave R2 when their snapshots expire, after seven days.
- **Reversal:** remove the job, the asset, the two models and the page's sections that read them.
