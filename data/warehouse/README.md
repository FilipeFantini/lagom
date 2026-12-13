# warehouse — the dbt project

The single dbt project ([ADR-0053](../../docs/adr/0053-repository-layout-infra-and-data.md)). It
reads bronze, which dlt loads, and builds silver and gold in the same Postgres
([ADR-0008](../../docs/adr/0008-postgres-for-all-layers.md)) or, in the cluster, in
DuckLake. It holds two projects' models: the earthquakes (USGS) and the Outdoor
Endurance Monitor ([ADR-0057](../../docs/adr/0057-outdoor-endurance-monitor.md)),
which reads Open-Meteo.

| Layer | Schema | Models | What it guarantees |
|---|---|---|---|
| bronze | `bronze` | none: declared as a `source` | raw, typed, every revision of an event |
| silver | `silver` | `models/staging/usgs/stg_usgs__events` | one row per event, its latest revision, typed and renamed, times in UTC `timestamptz`; every event type |
| gold | `gold` | `models/marts/seismic/fct_earthquakes`, `agg_earthquakes_daily_region` | the earthquakes that have a magnitude, with magnitude and depth classes; and per UTC day and region counts. **Contract enforced** |
| silver | `silver` | `models/staging/open_meteo/stg_open_meteo__{cities,forecast,air_quality,previous_runs,era5}` | one **view** per bronze table, row for row, typed and renamed with units in the names; the forecast keeps every issue |
| gold | `gold` | `models/marts/endurance/dim_endurance_city`, `fct_conditions_hourly`, `fct_forecast_hourly` | the cities; the conditions each had, hour by hour; and what the newest forecast says. **Contract enforced** |
| gold | `gold` | `models/marts/endurance/dim_endurance_rule`, `fct_endurance_verdict_hourly`, `fct_endurance_window` | the rule set with the models that apply each rule; the rule engine's verdicts on each city's newest forecast issue; and the favourable windows of that issue. They read the `endurance` source, the tables the Dagster asset `endurance/verdicts` writes. **Contract enforced** |
| seeds | `seeds` | `seeds/endurance_acsm_heat_regions`, `seeds/endurance_rules` | the endurance monitor's reference tables: the ACSM heat region of each Köppen class, and the rule set with its limits and citations ([ADR-0058](../../docs/adr/0058-the-endurance-rule-set.md)). Every column typed in `dbt_project.yml` |

Models are tables, rebuilt whole on each run (except `fct_conditions_hourly`, incremental): at about 300 000 events a year
that costs seconds, and it makes a re-run give the same result by construction
(protocol 16.1). The Open-Meteo silver models are the exception, views: see
[below](#the-open-meteo-models). `macros/generate_schema_name.sql` makes the schemas exactly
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

## The Open-Meteo models

Bronze holds five tables (`open_meteo_*`, [source](../sources/open_meteo/README.md)).
Dagster builds these models, and only these, after each Open-Meteo run
([orchestration](../orchestration/README.md)): the live job builds the cities, the forecast
and their gold (`dim_endurance_city`, `fct_forecast_hourly`) and the rule set's
(`dim_endurance_rule`); then the rule engine's verdict step runs; then the live job builds the
models over the verdicts (`fct_endurance_verdict_hourly`, `fct_endurance_window`). The history
job builds the history and its gold (`fct_conditions_hourly`, with the dimension). Each is
selected by what it reads (`+model`). The `usgs` job never builds them, nor they it.

- **Silver is a view.** It is bronze, row for row, and bronze holds millions of rows:
  previous runs and ERA5 are each hour of each of 203 cities since 2025-12-01, about 1.8
  million a year each. A table would copy them on every build, and DuckLake keeps the files a rebuild
  replaces until the snapshots that see them expire, 7 days later: R2's free 10 GB cannot
  hold that. A view costs nothing to build and is always as current as bronze. The cost is
  that the gold tables read through it.

- **Silver is bronze, one for one.** No filter, ranking or join: a test
  (`equals_source_row_count`, `tests/generic/`) checks that every silver model has as many
  rows as its bronze table. Columns are
  listed, not `select *`, so a column bronze loses or retypes fails the build and is
  named. Units are Open-Meteo's defaults and are in the names (`temperature_c`,
  `wind_speed_kmh`, `pm2_5_ugm3`, `shortwave_radiation_wm2`); `is_day` is a boolean
  that reads 1 and 0 only, anything else becomes null and fails its test. The air-quality
  model's UV index is `uv_index_cams`, so it cannot be mistaken for the weather's
  `uv_index`. Times are cast with `timestamptz`, not `timestamp with time zone`,
  because dbt's unit tests inject their inputs before the first `with` in a model's SQL.
- **`fct_conditions_hourly` is history.** One row per city and hour: the weather model's
  own value for the hour (Previous Runs, day 0, 17 variables) left-joined with the air
  quality of the same hour (16). ERA5 is an independent reference and stays in silver. **Null policy:** a row is never dropped or
  filled in. `is_complete` is true when all 17 weather variables, the air-quality row and
  its 10 non-pollen variables are present. Pollen is null outside Europe, which is expected
  and does not count, so Delhi's rows are complete without it and Madrid's carry zeros out
  of season. A warning test counts the incomplete hours per city on every build (during the
  backfill the air-quality history can trail the weather's by a chunk). **Scale:** the
  table is about 1.8 million rows by 37 columns in prod a year after its start (203 cities,
  hourly, since 2025-12-01; it was about 5 million from 2024-02-01, when the figures below
  were measured) and is **incremental**: each build deletes and inserts only the (city,
  hour) keys whose previous-runs row or air-quality row was loaded since the table was last
  built.
  A row's dlt load id (`_dlt_load_id`, carried by the silver views as `dlt_load_id`) says
  when; the table stores the largest ones it has seen (`previous_runs_load_id`,
  `air_quality_load_id`), so late air quality for older days is picked up, which a
  `valid_at` lookback would miss. A test builds the table after loads in different orders
  and checks it equals a full rebuild, row for row. Only `dbt build --full-refresh` rebuilds
  it whole, and that needs more memory than a run has (under Memory, below).
- **`fct_forecast_hourly` is the future.** One row per city and hour, from the city's own
  newest issue (not the table's: a city whose last run failed keeps its last forecast),
  from the issue's own hour on. No SQL reads the clock, so "future" is relative to the issue:
  a forecast starts at midnight UTC of its day, and the hours before the issue are history
  by then. The air-quality forecast reaches 5 days and the weather's 7, so the last two days
  have null air quality, and `air_quality_fetched_at` is null there.
- **`dim_endurance_city`** is the city list of the environment (5 cities in staging, 203 in
  prod); the pipeline's own columns stay in silver. It carries each city's `koppen_class`
  (Beck et al. 2023, looked up when the city list was made: the
  [source README](../sources/open_meteo/README.md#the-city-list) says how) and the
  `acsm_heat_region` the seed `endurance_acsm_heat_regions` gives that class. The join is a
  left join, so a class missing from the seed leaves the city with a null region, and the
  column's `not_null` test fails the build instead of the city vanishing. Both facts **join it**, so no fact has a
  city that is not in it: a city missing from the dimension would lose its rows there, and
  the row-count reconciliation against silver fails on the difference. That is the check that
  "no city in a fact is missing from the dimension", and it needs no test that reads both
  facts, which two jobs build apart (dbt selects a test when any of its parents is built, so
  such a test would run in a job that has built only one fact, and fail).
- **The verdicts are a source, and three models read them.** The rule engine
  (`data/orchestration/lagom_orchestration/verdicts.py`) writes `endurance.verdict_hourly` and
  `endurance.verdict_kept` in Python, as the last step but one of the live job, so they are
  declared as a dbt `source` (`_endurance__sources.yml`) whose `meta.dagster.asset_key` is
  the asset `endurance/verdicts`: Dagster orders the models that read them after it. A build
  of the whole project in one go needs the tables to exist, so CI builds the forecast's gold,
  stores the verdicts, and then builds everything (below).
  - `dim_endurance_rule` is the rule seed with `in_model_a`, true when every one of a rule's
    `inputs` is temperature, precipitation, wind speed or wind gusts. It is computed in SQL
    from the column, and a test in the orchestration project runs the model over the seed and
    fails if it disagrees with the engine's `RuleSet.for_model("A")`.
  - `fct_endurance_verdict_hourly` serves each city's newest issue, the largest `issued_at`
    of the city, with no clock: one row for each city, hour, model and sport. `level` is null
    for an hour not judged and is never read as favourable.
  - `fct_endurance_window` is the favourable windows of that issue, by gaps and islands: the
    favourable hours of a city, model and sport are numbered in time order, and an hour minus
    its number is the same for the hours of one run. A caution, an unfavourable, an unjudged
    or a missing hour ends a window. `window_end` is exclusive.
- **Hard limits fail the build.** Relative humidity and cloud cover between 0 and 100,
  precipitation, wind speed, wind gusts, PM10 and PM2.5 at least 0. They are physical
  limits, not a plausibility filter: a value outside them is not a measurement, and it
  stops the build before the next job reads it. A hot day or dirty air passes.
- **Retention reaches silver.** `lake_maintenance` deletes the forecast issues older than
  the environment's retention ([runbook](../../docs/runbook.md#the-open-meteo-jobs)), so
  `stg_open_meteo__forecast` holds the issues of the last 7 days in staging and 30 in prod.
- **Memory.** `profiles.yml` gives DuckDB `memory_limit` (256MB, or what
  `LAGOM_DUCKDB_MEMORY_LIMIT` says) and a temporary directory, `/tmp/duckdb`, through
  `config_options` (not `settings`: dbt-duckdb runs those on every cursor, and DuckDB refuses
  to move its temporary directory once it is in use). Without them DuckDB takes 80 % of the
  Pod's memory, which the Dagster process and dbt's own Python share, and its default spill
  directory is `.tmp` in the working directory, which is read-only in a run. Measured
  against synthetic bronze at prod size (203 cities, 2024-02-01 to 2026-11-27, 40 million
  previous-runs rows, a local lake, not R2) in a container limited to 1 GiB, running the
  Dagster job itself (`execute_in_process`, HTTP mocked): one day's history batch (1,139
  requests) peaks at 791 MiB of anonymous memory at 256MB (855 to 891 MiB at 384MB) with
  188 MiB of spill, and the live job (406 requests) at 735 MiB with 571 MiB under `/tmp`.
  The container's `memory.peak` reads the limit because of the page cache of local files;
  the anonymous figure is the one that kills. The margin is about 230 to 290 MiB. A **full
  refresh** of `fct_conditions_hourly` needs about 1.6 to 1.8 GiB (measured at 1500MB of
  DuckDB in a 3 GiB container, and 1539 MiB of anonymous memory at 1000MB in a 2 GiB one),
  so it does not fit a run and is launched with a larger limit ([runbook](../../docs/runbook.md#the-open-meteo-jobs)). The synthetic data
  compresses better than real data, so the real figures may be higher.
  Previous runs held 40 million rows while it carried leads 1 to 7, and `unique_combination`
  was not run on it; since 2026-12-13 it has ERA5's size and ERA5's test on `(city_id,
  valid_at)`. The dashboards' profile has no such limit: its queries are small.

## Seeds

`seeds/` holds two CSV files that `dbt build` loads into the `seeds` schema (not `silver` or
`gold`: `macros/generate_schema_name.sql` uses the `+schema` of `dbt_project.yml` as it is).
They are the endurance monitor's reference data, versioned with the code that reads them:

- **`endurance_acsm_heat_regions`**: one row for each of the 30 classes of the legend of
  Beck et al. (2023), with the ACSM heat region (1, 2 or 3) the operator decided for it.
  `dim_endurance_city` joins it.
- **`endurance_rules`**: one row for each rule and severity, with its variable, limit,
  sport, heat region, the raw columns it needs, its citation and its URL. The rule engine
  (`data/orchestration/lagom_orchestration/endurance/`) reads the same file by its path,
  checks it, and hashes its bytes into the `rule_version` stored with each verdict. The
  warehouse's tests check its values (`accepted_values` on `severity`, `comparator`,
  `variable`, `sport` and `heat_region`, and a unique `(rule_id, severity, sport,
  heat_region)`); the engine's check the rest (a caution limit less severe than its
  unfavourable one, one variable for each rule, inputs that match the variable).

Each column has a type in `dbt_project.yml` (`+column_types`). Without one, dbt guesses a
column's type from the file, and an edit (a limit of `-10` among whole numbers, a region
written `all`) could change it silently. Seeds are tables rebuilt whole on each build, and
the Dagster jobs build the ones a model selected reads (`+dim_endurance_city` includes the
heat-region seed, `+dim_endurance_rule` the rule seed). They have no gold contract: they are inputs, not a published interface.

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
| Contract | `_seismic__models.yml`, `_endurance__models.yml` | every gold model: column names and types are compared with the SQL before the table is written |
| Generic | the `_*__models.yml` files | `unique`, `not_null`, `accepted_values` on keys and classes (and on the seeds' severities, comparators, variables, sports and regions, and the 30 Köppen classes); `value_between` and `value_at_least` (`tests/generic/`) on latitude and longitude and on the hard limits above; `unique_combination` on the grain of the composite keys |
| Reconciliation | `tests/reconcile_*.sql`, `equals_source_row_count` | silver rows equal distinct ids in bronze; gold rows equal silver rows that pass gold's two filters (`event_type = 'earthquake'` and `magnitude is not null`), so a row gold drops or adds for any other reason fails; the daily counts add up to gold rows. Open-Meteo: each silver view has its bronze table's rows; `fct_conditions_hourly` has one row per distinct (city, hour) of silver previous runs; `fct_forecast_hourly` has one row per distinct (city, hour) of the newest issue of each city, found again by ranking the issues, from the issue's hour on; `dim_endurance_city` is the size of the silver list; `reconcile_verdicts_vs_forecast`: each city's verdicts are of the forecast's issue, four for each of its hours (two models by two sports), and no (city, hour, model, sport) the forecast has is missing. A city missing from the dimension drops its rows from a fact, which the first two catch |
| Warning | `tests/warn_conditions_incomplete.sql` | the hours of `fct_conditions_hourly` with `is_complete` false, by city (first and last hour). Severity `warn`, as below |
| Warning | `tests/warn_silver_earthquakes_without_magnitude.sql` | lists the silver earthquakes with no magnitude (id, origin time, revision time, place). Severity `warn`: `dbt build` logs `WARN <n>` and still succeeds, and in Dagster the result is a check of severity WARN, not a failed run |
| Privileges | `tests/gold_reader_privileges.sql` | `gold_reader` can read every gold relation and use the `gold` schema, reads nothing in bronze or silver, and writes nowhere — checked in the database's catalogue, after both gold models are built |
| Unit | `unit_tests:` in the model files | given rows and expected rows: latest revision, region parsing, type conversion, class boundaries, UTC day boundary; Open-Meteo: every forecast issue kept and `is_day` read strictly, units in the names, each city served from its own newest issue from the issue's hour on, `is_complete` with and without pollen, each city given its heat region by its Köppen class (and a class the seed lacks given none), the rules model A applies marked by their inputs, each city served from its newest verdict issue, and the favourable windows cut at a caution, an unjudged hour and a missing hour |
| Freshness | `_usgs__sources.yml`, `_open_meteo__sources.yml`, `_endurance__sources.yml` | USGS: newest `updated` in bronze, warn after 13 hours, error after 25. Open-Meteo: forecast `issued_at` warn 3 h, error 6 h; air quality `fetched_at` warn 14 h, error 26 h; previous runs and ERA5 by the time of their last load, `to_timestamp(cast(_dlt_load_id as double))`, warn 9 days, error 16: the history job loads daily during a backfill and about weekly after it (`min_days` is 7). The hour described would measure how far a backfill has got, not whether the job loads, and failed every hour during one (#214); the alarm says `newest load (a load time, not an hour of data)`. Endurance hourly verdicts: `computed_at` warn 3 h, error 6 h. Dagster runs `dbt source freshness` separately from `dbt build` |

A reconciliation test reads bronze live. If dlt loads between the silver build
and the test, it fails for a reason that is not a defect: run the build again.

**In CI**, every pull request runs `dbt build` on the `lake` target over hand-made
bronze tables, [`ci/bronze_usgs_events.sql`](ci/bronze_usgs_events.sql) (15 rows) and
[`ci/bronze_open_meteo.sql`](ci/bronze_open_meteo.sql) (two cities, up to 49 hours of the
newest forecast: 2, 108, 116, 6 and 6 rows), no real data, in a DuckLake on the runner's disk,
loaded by [`ci/load_fixture.py`](ci/load_fixture.py). No credential, no R2, no Postgres.
The order is that of an `open_meteo_live` run: `dbt build` of the forecast's gold
(`+fct_forecast_hourly +dim_endurance_city`, with `--indirect-selection cautious` so that the
tests that also read a model it does not build wait), then
[`ci/store_verdicts.py`](ci/store_verdicts.py), which runs the rule engine's own verdict step
over that gold with a fixed clock (392 verdicts of the newest issue), then `dbt build` of the
whole project. It runs the models, the contracts, the unit tests, the data tests and the
reconciliations (`PASS=186 WARN=1` on 2026-12-05), with the same dbt and DuckDB
versions as the image, since dbt-duckdb is locked in
[`data/orchestration/`](../orchestration/pyproject.toml). The rows are
chosen to reach each rule: two revisions of one event, every magnitude and
depth class, a quarry blast and an earthquake with no magnitude (silver, not gold; the
latter makes the warning test report `WARN 1`), a status in capitals, a place
with no comma, an event after midnight UTC, and the two seconds either side of
the edge of the dashboards' 30-day window
([`data/dashboards/`](../dashboards/README.md)). The Open-Meteo rows are chosen the same
way: Madrid, in Europe, with pollen, and Delhi, outside it, with every pollen column null;
two issues of each city's forecast, the older with an hour before its own issue, and the
newer reaching 49 hours past its start (so the Atlas's 24-hour and 48-hour counts differ and
the 49th hour is outside both); air quality for the 12 hours before the newer issue (the
US AQI's NowCast looks back that far) and up to 6 hours short of the last forecast hour; a lead-1 row beside each lead-0 hour; and
an hour at the hard limits (humidity and cloud cover at 100, precipitation, wind and PM at
0), which must pass. The newer issue is arithmetic, with no `sin()` (a result must not depend on a
platform's libm): Madrid is mild with a gale (unfavourable for both sports), a windy hour, gusts
that only cycling counts, rain, and a UV hour; Delhi is hot in the day (heat, a rule model A
lacks) and PM2.5 at 80 for 12 hours (air quality, another rule A lacks). A fixture row that breaks a test fails the check.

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
- **The Open-Meteo models are built and tested on the `lake` target only.** Their SQL
  is plain and portable, and `gold_reader_privileges` lists their gold models so that, on
  Postgres, the grants are checked after they are built; but nothing builds them there
  (CI, Dagster and the fixture are DuckDB), so a Postgres build is untried.
- **Freshness of the history tables describes the hour, not the load.** Previous runs and
  ERA5 are loaded a week at a time; a stalled backfill and a slow week look alike until the
  newest `valid_at` is compared with the backfill's progress (`remaining` in the run's
  log, [runbook](../../docs/runbook.md#the-open-meteo-jobs)).
