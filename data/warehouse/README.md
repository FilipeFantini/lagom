# warehouse — the dbt project

The single dbt project ([ADR-0053](../../docs/adr/0053-repository-layout-infra-and-data.md)). It
reads bronze, which dlt loads, and builds silver and gold in the same Postgres
([ADR-0008](../../docs/adr/0008-postgres-for-all-layers.md)).

| Layer | Schema | Models | What it guarantees |
|---|---|---|---|
| bronze | `bronze` | none: declared as a `source` | raw, typed, every revision of an event |
| silver | `silver` | `models/staging/usgs/stg_usgs__events` | one row per event, its latest revision, typed and renamed, times in UTC `timestamptz`; every event type |
| gold | `gold` | `models/marts/seismic/fct_earthquakes`, `agg_earthquakes_daily_region` | the earthquakes that have a magnitude, with magnitude and depth classes; and per UTC day and region counts. **Contract enforced** |

Models are tables, rebuilt whole on each run: at about 300 000 events a year
that costs seconds, and it makes a re-run give the same result by construction
(protocol 16.1). `macros/generate_schema_name.sql` makes the schemas exactly
`silver` and `gold`, and stops the run for a model that names none.

## What the models decide

- **Latest revision.** Bronze keeps every revision of an event. Silver ranks
  them by `updated` and keeps the first, so a revised magnitude or a change from
  `automatic` to `reviewed` replaces the older row.
- **Earthquakes without a magnitude.** USGS now and then publishes an
  earthquake with none (`aka2026xhqfom`, reviewed, 2026-11-24: `mag` null).
  A class and every magnitude figure need one, so gold keeps such an event out
  and silver keeps it. Gold's two filters are `event_type = 'earthquake'` and
  `magnitude is not null`. The warning test below counts what the second one
  leaves out, on every build. If USGS revises the event with a magnitude,
  silver holds that latest revision and the event enters gold on the next
  build, with no manual step.
- **Region** is the text after the last comma of `place`, trimmed; a place with
  no comma is its own region (`Fiji region`).
- **Classes.** Magnitude: below 2 micro, 4 minor, 5 light, 6 moderate, 7 strong,
  8 major, from 8 great. Lower bounds are inclusive. Depth: below 70 km shallow,
  up to 300 km intermediate, deeper deep. A null stays null, so the not-null
  tests on magnitude, depth, and both classes fail instead of filing it under a
  class; for magnitude the filter above keeps a null out of gold, so those
  tests now guard the filter. A place ending in a comma gives a null region, not an empty one.
- **Time.** `to_timestamp` reads epoch milliseconds as UTC; no timestamp is
  naive. The daily aggregate cuts the day explicitly at UTC. No SQL here reads
  the clock; only the freshness check below compares with `now`, because that
  is what freshness means.

## Metadata contract

dbt's documentation page ([ADR-0056](../../docs/adr/0056-the-data-console.md))
is built from what the project declares, so the declarations are required, and
CI fails where one is missing (`python -m lagom_orchestration.metadata_contract`,
job `dashboards (render)`). It names no source or model:

- **Every gold model** has a `description`, `config: contract: {enforced: true}`
  and `config: meta: {owner: <GitHub account>}`, in its properties file
  (`models/marts/<area>/_<area>__models.yml`).
- **Every report** (a board in `data/dashboards/charts`) has an exposure in
  the same area's `_<area>__exposures.yml`: `name` equal to the board's `id`,
  `type: dashboard`, a `url` (root-relative, so each environment's page links
  its own host), an `owner`, and `depends_on` listing exactly the models the
  board reads with `ref()`, counting those in the partial it `extends`.
- A manifest with no gold model, or a charts directory with no board, fails.

The page's front page is [`models/overview.md`](models/overview.md), dbt's
`__overview__` docs block. It presents Lagom and names no source.

Silver and bronze have no such rule.

## Tests

`dbt build` runs them in dependency order and stops a model's dependents when it
fails.

| Kind | Where | What |
|---|---|---|
| Contract | `_seismic__models.yml` | both gold models: column names and types are compared with the SQL before the table is written |
| Generic | the `_*__models.yml` files | `unique`, `not_null`, `accepted_values` on keys and classes; `value_between` (`tests/generic/`) on latitude and longitude |
| Reconciliation | `tests/reconcile_*.sql` | silver rows equal distinct ids in bronze; gold rows equal silver rows that pass gold's two filters (`event_type = 'earthquake'` and `magnitude is not null`), so a row gold drops or adds for any other reason fails; the daily counts add up to gold rows |
| Warning | `tests/warn_silver_earthquakes_without_magnitude.sql` | lists the silver earthquakes with no magnitude (id, origin time, revision time, place). Severity `warn`: `dbt build` logs `WARN <n>` and still succeeds, and in Dagster the result is a check of severity WARN, not a failed run |
| Privileges | `tests/gold_reader_privileges.sql` | `gold_reader` can read every gold relation and use the `gold` schema, reads nothing in bronze or silver, and writes nowhere — checked in the database's catalogue, after both gold models are built |
| Unit | `unit_tests:` in the model files | given rows and expected rows: latest revision, region parsing, type conversion, class boundaries, UTC day boundary |
| Freshness | `_usgs__sources.yml` | newest `updated` in bronze: warn after 13 hours, error after 25. **Run separately**, `dbt source freshness`; `dbt build` does not |

A reconciliation test reads bronze live. If dlt loads between the silver build
and the test, it fails for a reason that is not a defect: run the build again.

**In CI**, every pull request runs `dbt build` on the `lake` target over a
hand-made bronze table, [`ci/bronze_usgs_events.sql`](ci/bronze_usgs_events.sql):
15 rows, no real data, in a DuckLake on the runner's disk, loaded by
[`ci/load_fixture.py`](ci/load_fixture.py). No credential, no R2, no Postgres.
It runs the models, the contracts, the unit tests, the data tests and the
reconciliations (`PASS=34 WARN=1` on 2026-11-28), with the same dbt and DuckDB
versions as the image, since dbt-duckdb is locked in
[`data/orchestration/`](../orchestration/pyproject.toml). The rows are
chosen to reach each rule: two revisions of one event, every magnitude and
depth class, a quarry blast and an earthquake with no magnitude (silver, not gold; the
latter makes the warning test report `WARN 1`), a status in capitals, a place
with no comma, an event after midnight UTC, and the two seconds either side of
the edge of the dashboards' 30-day window
([`data/dashboards/`](../dashboards/README.md)). A fixture row that breaks a
test fails the check.

What CI does not cover: `gold_reader_privileges` (it needs a Postgres role, and
`dbt_project.yml` enables it on the `postgres` target only), freshness, and
anything only real data shows: a column dlt adds, renames or retypes reaches
the fixture only when someone edits it, so the first proof of such a change is
the next run in staging. Dagster runs `dbt build` on the `lake` target after
every dlt load, in staging and prod
([`data/orchestration/`](../orchestration/README.md)).
The CronJobs that ran it on Postgres were retired on 2026-11-07
([ADR-0033](../../docs/adr/0033-dagster-alerts-through-healthchecks.md)).

## Run it against dev

Per [ADR-0014](../../docs/adr/0014-develop-against-staging.md) the code runs on
your machine and the data lives in `lagom_dev`, in staging's Postgres. Get the
password into the shell and forward the port as the runbook describes
([runbook.md, Postgres, Staging](../../docs/runbook.md#staging)); it
holds the password in `PGPASSWORD`. Then, from the repository root:

```sh
export LAGOM_PG_HOST=127.0.0.1 LAGOM_PG_PORT=15432 LAGOM_PG_USER=lagom_dev \
       LAGOM_PG_DBNAME=lagom_dev LAGOM_PG_SSLMODE=disable
export LAGOM_PG_PASSWORD="$PGPASSWORD"

dbt() { uv run --project data/warehouse --locked dbt "$@" \
          --project-dir data/warehouse --profiles-dir data/warehouse; }
dbt build
dbt source freshness
```

`profiles.yml` is committed because it holds no value: every setting is read
from `LAGOM_PG_*` and none has a default. A missing variable stops dbt naming
it, with one dbt quirk: for `password` dbt falls back to the literal template
text, so a missing `LAGOM_PG_PASSWORD` shows up as Postgres refusing the login,
not as a message naming the variable.

**`sslmode=disable` is deliberate here.** `kubectl port-forward` closed the
tunnel after the first TLS session ended, so a second connection (dbt opens
several) failed. The hop it carries is already encrypted: Tailscale between your
machine and the node, TLS between `kubectl` and the API server. What is given up
is Postgres's own TLS inside that tunnel, the accepted residual. Do not copy
`disable` to a connection that does not go through a port-forward.

Lint, as CI runs it (dialect `postgres`, jinja templater, config in
`.sqlfluff`):

```sh
uv run --project data/warehouse --locked sqlfluff lint data/warehouse
```

## Two targets: Postgres and DuckLake

`dev` (and the CronJobs' environment) builds on Postgres. `lake` builds the
same models on DuckLake with DuckDB, for the SME stack run by Dagster
([ADR-0026](../../docs/adr/0026-dagster-one-instance-per-environment.md)). Its
settings are listed in `profiles.yml` and in the code location's
[README](../orchestration/README.md). Three things differ by target:

- The SQL is portable: `trim`, not Postgres's `btrim`.
- The `gold_reader` grants and the privileges test run on Postgres only.
  DuckLake has no per-table grants: read access there is an R2 token and a
  catalog role ([ADR-0023](../../docs/adr/0023-sme-stack-duckdb-on-ducklake.md)).
- **Partial parsing can carry one target's result into the other.** Pass
  `--no-partial-parse` when switching targets in the same checkout.

## Image

No image of its own since 2026-11-07: `lagom-warehouse` ran only in the
CronJobs on Postgres, retired that day
([ADR-0033](../../docs/adr/0033-dagster-alerts-through-healthchecks.md)). The
project is bundled into `lagom-orchestration`, whose `warehouse` asset runs
`dbt build` on the `lake` target
([`data/orchestration/`](../orchestration/README.md)).

## Known limits

- **`region` is USGS's text, not a normalized name.** It is whatever follows the
  last comma of `place`, so California appears as `CA` while other states are
  spelled out (`Alaska`, `Texas`). Seen in the first real build, 2026-10-17.
  Normalizing it needs a lookup the source does not provide; until then,
  aggregates by region compare like with like only within one naming style.
