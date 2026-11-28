# ADR-0057 — The `usgs` job runs every hour

- **Status:** Accepted
- **Date:** 2026-11-28
- **Decided by:** the operator, in conversation on 2026-11-28: run USGS every
  hour instead of every 30 minutes.
- **Amends:** [ADR-0018](0018-pipeline-heartbeat.md) decision 2 and
  [ADR-0033](0033-dagster-alerts-through-healthchecks.md) (the check's
  schedule), [ADR-0026](0026-dagster-one-instance-per-environment.md) (the
  job's schedule).

## Context and problem

The `usgs` job has run every 30 minutes since the CronJobs. USGS publishes
about nine events an hour, the boards show daily aggregates, and nothing reads
the lake at a finer grain than an hour. Each run still costs a Pod start, a
dlt load, a `dbt build`, a dashboards render and a few small Parquet files on
R2 that `lake_maintenance` later merges.

## Decision

1. **The `usgs` schedule is `0 * * * *` (UTC).** The `dashboards` job keeps
   following each successful `usgs` run, so it also runs hourly.
2. **Each environment's Healthchecks.io check uses the same cron, grace
   20 minutes.** A healthy run still pings within 20 minutes of its tick.

## Consequences

- Rollout: both checks move to `0 * * * *` before the change syncs. Until
  then the 30-minute runs ping more often than the check expects, which is
  harmless; the other order would alarm every hour.
- Half the runs: half the R2 writes and Pod starts, and fewer small files for
  compaction. Memory use per run does not change, since one run holds the
  slot at a time.
- Gold and the boards are up to an hour behind USGS instead of 30 minutes.
  Source freshness (warn after 2 hours, error after 6) still holds.
- The cursor (`updatedafter`) reads every revision since the last load, so a
  longer interval loads more rows per run and loses none.
- The heartbeat's worst case from "nothing runs" to e-mail grows from about
  50 to about 80 minutes. A failed run still alerts at once through `/fail`.

## Reversal

Set the schedule and both checks back to `*/30 * * * *`. Change the checks
first when going to a longer interval and last when going to a shorter one, so
the checks never expect pings the schedule does not send.
