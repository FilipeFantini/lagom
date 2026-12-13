# ADR-0060 — One environment: merge to prod, and a local DuckLake for development

- **Status:** Accepted
- **Date:** 2026-12-13
- **Decided by:** the operator, in conversation on 2026-12-13: the staging
  environment is retired. This is a personal project, and staging's memory is
  wanted for other things, the observability stack first
  ([ADR-0059](0059-observability-every-stage-and-the-node.md)). Delivery becomes
  merge → prod. Local development no longer uses staging's Postgres; it uses a
  local DuckLake.
- **Supersedes:** [ADR-0007](0007-three-environments.md) (three environments:
  dev local, staging and prod on one node) and
  [ADR-0014](0014-develop-against-staging.md) (develop against staging, with no
  local services).
- **Amends:**
  - [ADR-0015](0015-images-on-ghcr.md), decision 3 and its 2026-10-19 note:
    there is no promotion through staging, and `tools/promotion_check.py` is
    removed. Prod pins a digest built from `main` by the `images` workflow; the
    automation of that pin comes next (decision 4).
  - [ADR-0026](0026-dagster-one-instance-per-environment.md): one Dagster, in
    prod; "one instance per environment" now means one.
  - [ADR-0046](0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md):
    the lean staging it kept (decisions 1 and 2, what stood of them after
    [ADR-0052](0052-streaming-leaves-the-platform.md)) is removed; decisions 5,
    6 and 8 stand, and decision 6's one run slot is now prod's only.
  - [ADR-0059](0059-observability-every-stage-and-the-node.md), decisions 3
    and 5, where they name staging: one Healthchecks.io project and one
    environment label, prod's, and VictoriaMetrics admits Grafana and `prod`.

## Context and problem

Since [ADR-0007](0007-three-environments.md), a change reached prod through
staging: a namespace on the same node with its own Postgres, Dagster, buckets and
secrets. A code change took three pull requests: the code, the staging digest,
and the prod digest ([ADR-0015](0015-images-on-ghcr.md)), with staging's runs
watched in between. The Open-Meteo work of late November showed what that costs:
a week between a merge and its arrival in prod was common.

Staging requests **1,708 MiB** of the node's memory (Postgres 300, the Dagster
daemon and code server 640, one run 768): more than a third of the 4,734 MiB the
budget counts, and more than the observability stack ADR-0059 plans (about
336 MiB, estimated). The operator wants that memory for other things, and wants
to deliver without a week of promotion.

What staging caught, and what else catches it today:

- **Code that does not import, build or test.** CI: tests and types for every
  source, the code location and the tools, and the image's build and smoke
  test on every pull request.
- **Models that do not build, or build wrong numbers.** CI: `dbt build` on a
  fixture lake with the unit tests, data tests and reconciliations, in the order
  of a real run, verdicts included; the dashboards' render reconciled against
  fixture gold.
- **Leaked secrets and known vulnerabilities.** CI's secret scan of the whole
  history, CodeQL and Dependabot
  ([ADR-0048](0048-dependency-and-code-scanning-for-the-public-repository.md)).
- **What only real data or the cluster shows**: a column the source adds or
  drops, a run that needs more memory or time on real volumes, a credential or
  network path that does not work. Nothing in CI catches these. Staging did,
  some of the time: several defects of the last months were found there
  (Dagster's driver on its first tick, a role's connection limit on the first
  render, the S3 part size on its compaction).

## Requirements and constraints

- Free the memory staging holds, for the observability stack first.
- A merged change reaches prod without a second and third pull request.
- Local development needs no cluster, no R2 and no credential, and runs the
  same models on the same table format as prod.
- A change that breaks prod is reversed in minutes, and the data it damaged is
  rebuilt, not lost.
- The resource budget, the manifest policy and the guarded paths keep working.

## Alternatives considered

**Keep staging as it is.** It is the only place a change meets real data and the
cluster before prod. Rejected by the operator: 1,708 MiB and a week of promotion
for a personal project whose data any re-run rebuilds.

**Staging on demand** (ADR-0046's first idea, then ADR-0047's on/off). Its
workloads off by default and switched on to validate a change. Rejected: the
namespace, volume, buckets, secrets and quota stay, and so does the work of
keeping them current; the memory must still be free whenever it is switched on,
so it cannot be given to a resident stack; and a switch nobody uses is not a
gate.

**A smaller staging**: Postgres alone, or Dagster with a smaller run. Rejected:
what staging catches comes from running the real jobs on real data, at real
sizes; a staging that cannot run a real run does not catch what CI misses, and
still costs a Postgres and a quota.

## Decision

1. **One environment, prod.** The Applications `dagster-staging` and
   `postgres-staging`, their directories in `infra/`, staging's sealed Secrets
   and its ResourceQuota leave Git. The operator removes what Git does not hold
   (the namespace, the R2 buckets and tokens, the Healthchecks.io check, the
   ruleset's required check), by the runbook's *Retire staging (once)*.
2. **Delivery is merge → prod.** A code change merges to `main`, which builds
   the image; a pull request pins its digest in `infra/dagster-prod/values.yaml`.
   The CI job `promotion (prod pins only staging's digests)` and
   `tools/promotion_check.py` are removed: they assert an order that no longer
   exists. The manifest policy still requires this repository's images to be
   pinned by digest.
3. **Local development is a local DuckLake.** dbt's default target, `dev`, is
   the `lake` target's attach, read from the same `LAGOM_LAKE_*` variables,
   with the catalog in a local file, the Parquet files in a local directory, no
   R2 secret and no memory settings. The Postgres `dev` target, the database
   `lagom_dev` and the role behind it go. The fixture build CI runs is the
   first local path; real data loads into the same lake with dlt's DuckLake
   destination. `LAGOM_ENVIRONMENT=dev` replaces `staging` for a local run of
   the code location: the five contrasting cities and 7 days of forecasts. The
   cities' flag `in_staging` becomes `in_dev`. The columns of
   `bronze.open_meteo_cities` are frozen by its schema contract, so a live run
   on the new image fails until the Open-Meteo history restart (ADR-0057's
   amendment of 2026-12-13) drops that table and dlt's schema; the restart is
   launched right after the first deploy of this change.
4. **Next, not in this change:** the prod digest is pinned automatically on
   merge, after the image is built and smoke-tested, and the image is scanned
   for known vulnerabilities before it is pinned. Both pass the same checks
   and reviewer.

## Consequences

**Positive.**

- 1,708 MiB of requests are free: the budget counts 3,026 MiB of the 5,632 MiB
  ceiling.
- A change reaches prod in one pull request plus its pin, and in one once the
  pin is automated.
- Local development needs nothing but `uv`: no port-forward, no tailnet, no
  password.
- Fewer things to keep current: one Dagster, one Postgres, one set of buckets,
  tokens and Secrets, one alarm check.

**Negative, the trade-off accepted.**

- **A change that passes the fixtures but breaks on real data reaches prod.**
  The fixtures are small and hand-made; a column the source changes, a run that
  needs more memory on real volumes, or a credential or network path that only
  the cluster has, is first seen in prod. What limits the damage:
  - **Rollback is a revert of the pin**: a pull request that puts back the
    previous digest, reconciled in minutes.
  - **The data is rebuilt by re-running**: every load merges or replaces on its
    key, so a job run again after the fix produces the same rows, not
    duplicates.
  - **Prod's Postgres is backed up**, WAL hourly and a base backup daily, kept
    14 days ([ADR-0027](0027-hourly-wal-archiving-and-14-day-prod-retention.md)):
    the catalog and Dagster's history can be restored.
  - **DuckLake keeps 7 days of snapshots**, so a table can be read, or put back,
    as it was before a bad run.
- **Prod's runs are the first real-data runs** of a change. A failed run alarms
  as before; a wrong number that passes the tests is caught only by the data
  tests on real data in prod's own build.
- **No place to rehearse an infrastructure change.** A new chart version, a
  Postgres setting or a NetworkPolicy is applied to prod directly, after
  `helm template`, `kubectl diff` and the budget check.

## Risks, cost, and reversal

- **Unverified:** whether the defects staging found will now be found by prod's
  alarm before they cost data. The first months of merge → prod say; a staging
  environment returns by the trigger in
  [Platform](../platform.md#deliberately-absent-and-when-it-enters).
- **The operator's clean-up is manual** (decision 1). Until it is done, the
  staging namespace keeps running from its last synced state, outside Git, and
  its schedules keep writing to staging's buckets.
- **Cost:** none. R2 holds less, and Healthchecks.io one check fewer.
- **Reversal:** restore the two Applications and their directories from Git
  history, seal new Secrets for the namespace, recreate the buckets and tokens,
  and bring back the promotion check and the required status. About a day of
  work, and 1,708 MiB of requests that must then be free.
