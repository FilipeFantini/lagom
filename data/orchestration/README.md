# data/orchestration/

The platform's Dagster code location ([ADR-0026](../../docs/adr/0026-dagster-one-instance-per-environment.md)).
One image, `lagom-orchestration`, runs both the code server and every run Pod.

| Path | What it is |
|---|---|
| `lagom_orchestration/definitions.py` | The `Definitions`: each source's assets, the dbt project as assets, the jobs and their schedules |
| `lagom_orchestration/environment.py` | Which environment a run is in (`LAGOM_ENVIRONMENT`) and what the Open-Meteo source does there: its cities and how long it keeps forecasts |
| `lagom_orchestration/alarm.py` | The two sensors that report to the operator's Telegram chat: a failed run at once, a daily summary ([ADR-0062](../../docs/adr/0062-healthchecks-watches-the-platform-and-pipelines-report-to-telegram.md)) |
| `lagom_orchestration/freshness.py` | The hourly read-only `dbt source freshness` run and its operator-facing failure message |
| `lagom_orchestration/observability.py` | The stage and project tags and the gold table measurements emitted by dbt assets |
| `lagom_orchestration/stage_metrics.py` | The sensor that pushes each finished run's results to VictoriaMetrics ([ADR-0059](../../docs/adr/0059-observability-every-stage-and-the-node.md), decision 7) |
| `lagom_orchestration/dashboards.py` | The `dashboards` job's step (render, check, watermark, upload to R2) and the sensor that starts it after each `usgs` run ([ADR-0044](../../docs/adr/0044-per-job-credentials-and-the-dashboards-publishing-path.md)) |
| `lagom_orchestration/portal/` | The `dashboards` job's last step: the portal, a page for each project and one for the platform, published under `portal/` ([ADR-0063](../../docs/adr/0063-the-portal-every-project-and-tool-one-click-away.md), [ADR-0066](../../docs/adr/0066-each-project-a-page-with-its-finding.md)) |
| `lagom_orchestration/dbt_docs.py` | The `dashboards` job's second step: dbt's documentation as one checked page, published as `docs/index.html` ([ADR-0056](../../docs/adr/0056-the-data-console.md)) |
| `lagom_orchestration/metadata_contract.py` | CI's check that every gold model and every board declares what the documentation needs; it runs in CI, not in a job |
| `lagom_orchestration/endurance/` | The endurance rule engine ([ADR-0058](../../docs/adr/0058-the-endurance-rule-set.md)): pure functions over arrays, with no Dagster and no lake. `indices.py` (WBGT by `thermofeel`, the sun's angle, wind chill), `aqi.py` (the US AQI from concentrations) and `rules.py` (loads and checks the warehouse's `endurance_rules` seed, judges hours by model A or B). The `open_meteo_live` job's last step calls it through `verdicts.py` |
| `lagom_orchestration/verdicts.py` | The step that stores the verdicts ([ADR-0058](../../docs/adr/0058-the-endurance-rule-set.md), decision 9): reads each city's newest issue from gold, with the 12 hours of air quality before it from silver, judges models A and B, and writes `gold.endurance_verdict_by_issue` and `gold.endurance_verdict_kept` in one DuckLake transaction ([ADR-0064](../../docs/adr/0064-every-lake-schema-is-a-layer.md)). |
| `lagom_orchestration/lake.py` | Attaching the environment's DuckLake (read-only on request), its daily maintenance (with the retention of the Open-Meteo forecasts and of the hourly verdicts), and the grants of the catalog's read-only role |
| `Dockerfile` | Built from the repository root: it bundles `data/sources/*/ingestion`, `data/sources/*/assets` (and the Open-Meteo city list), `data/warehouse` (with its seeds) and the dashboards' boards (`data/dashboards`), and installs dbt Charts |
| `tests/` | The code location loads, and its graph, schedules and alarm sensors are the intended ones; the endurance engine's indices, AQI and rules |

**Jobs.**

- `usgs`, at 06:00 and 18:00 UTC: `usgs/events` (dlt into DuckLake), then `dbt build`
  on the warehouse's `lake` target.
- `open_meteo_live`, every two hours at :20 UTC (`20 */2 * * *`): the asset
  `open_meteo_live_bronze` loads the cities and the newest weather forecasts, and the air
  quality at 10:20 and 22:20 only (CAMS updates every 12 hours) and in any run while its table
  has no row (an environment's first, so the models after it find the table), for the environment's
  cities (203 in prod, the 5 of the `dev` subset in a local run); then `dbt build` of the cities' and the forecast's models and
  the rule set's (`+fct_forecast_hourly +dim_endurance_city +dim_endurance_rule`). Every key is
  reported on every run, air
  quality with `rows_loaded` 0 outside its hours, because Dagster skips the models after
  an asset that reports nothing. The next step is the asset `endurance/verdicts`, which
  depends on the forecast, the cities and the air quality, so it runs after the dbt step: it
  judges each city's new issue with the endurance rule engine (models A and B, running and
  cycling) and stores the verdicts in gold: `endurance_verdict_by_issue`,
  one row for each issue, hour, model and sport, and `endurance_verdict_kept`, the permanent `final` and
  `day_before` verdict of each hour. It writes in one transaction, so a rerun of the same
  issue changes nothing, fails if the forecast is empty, and logs the verdicts by model and
  level, `wbgt_not_converged` and the run's memory peak. It limits its DuckDB to 256MB, as dbt's
  `lake` target does ([data](../../docs/data.md#endurance-verdicts)). The last step is `dbt build`
  of the models over the verdicts (`fct_endurance_verdict_hourly`, `fct_endurance_window`, and
  `reconcile_verdicts_vs_forecast`, which fails the run if the verdicts are not those of the
  forecast gold serves). The dbt source of those models carries the asset's key in its
  `meta.dagster`, so the graph draws them after it. That is one `@dbt_assets`, `warehouse`,
  both upstream and downstream of the verdict asset: Dagster cuts a multi-asset that can be
  subsetted into one step for each part of the graph a run selects, so a live run has four
  dbt-and-verdict steps, in this order, and no second `@dbt_assets` is needed
  (`tests/test_definitions.py` pins it, from the graph and by running the selection with dbt
  replaced). The step's name is Dagster's (`warehouse`, `warehouse_2`, `warehouse_3`) and not
  stable, and each logs the run's memory peak.
  Dagster attaches the reconciliation check to the verdict model. The earlier
  dbt step excludes it so it cannot read the verdict table before it is built.
- `endurance_study`, daily at 05:05 UTC: the assets `endurance/study_profile` and
  `endurance/study_reduction`
  ([`endurance/study.py`](lagom_orchestration/endurance/study.py)) judge the last year and store
  its counts, then dbt builds the two models over them.
- `open_meteo_history`, daily at 03:40 UTC: the asset `open_meteo_history_bronze` loads
  past days of previous runs, air quality and ERA5, in that order (ERA5 last), within
  3,000 weighted calls (`--max-weighted-calls`); then `dbt build` of the history models
  (`+fct_conditions_hourly +dim_endurance_city` and the ERA5 view). `fct_conditions_hourly`
  is incremental: an hour is rebuilt when a load rewrote either of its inputs, so a day's
  load rewrites a day's hours, not the table. The budget spreads the
  backfill from 2025-12-01 (about 26,900 calls) over about nine days, keeps a day
  under Open-Meteo's 10,000 and a month under its 300,000 beside the live runs, and in
  steady state is a ceiling: a (resource, city) with fewer than 7 days pending waits, so
  most daily runs make no request, report nothing and **skip the models**
  ([source](../sources/open_meteo/README.md#history-the-backfill-and-the-weekly-runs)). The
  air quality it loads belongs to the live asset's key: Dagster allows one producer a key.
  A run launched by hand with the tag `lagom/open-meteo-restart` = `true` restarts the
  history: its first load drops the Open-Meteo tables and the progress, and its `dbt build`
  is a full refresh (`dbt_build_args`;
  [runbook](../../docs/runbook.md#the-open-meteo-jobs)).
- `lake_maintenance`, daily at 04:15 UTC: first delete the Open-Meteo forecast issues older
  than the environment's retention (30 days in prod, 7 in a local run; it logs the count), and the
  `gold.endurance_verdict_by_issue` rows of those issues by the same cut-off (it logs that count
  too; `gold.endurance_verdict_kept` is never touched, and a table not made yet is not an error);
  then merge small files, expire snapshots
  older than 7 days, and delete the files nothing references (DuckDB held to
  `LAGOM_DUCKDB_MEMORY_LIMIT`, spilling to `/tmp/duckdb`, as in dbt's builds; the step logs the
  container's memory peak); and, as a step of
  its own, grant the catalog's read-only role `lake_reader` `SELECT` on the
  DuckLake schema. The step fails if the role does not exist
  ([ADR-0044](../../docs/adr/0044-per-job-credentials-and-the-dashboards-publishing-path.md)).

- `dashboards`, after each successful `usgs` run (the sensor
  `render_dashboards_after_usgs`): the asset `dashboards/pages` renders the
  boards of `data/dashboards` against the lake **read-only**, checks them,
  stamps each page `Page built at <UTC time>`, and uploads the pages to the
  environment's dashboards bucket (R2, public, on a custom domain). It holds
  `lake_reader`'s password, a read-only R2 token and the bucket's token
  (`DASHBOARDS_ENV`), and none of the owner's or the lake's write token. In order:
  `dct validate --strict --warehouse`, `dct render`, `check_boards.py`, the
  watermark check, the upload, then the removal of pages no longer boards.
  Every command has a timeout, and `dct` runs with the lake's variables only.
  Then the asset `dashboards/docs` (`deps` on `pages`, so the reports are
  current if it fails) runs `dbt docs generate --static` against the lake
  read-only, refuses a page with usage statistics on, an incomplete catalog or
  markup that loads a script or other tag from outside (a best-effort guard;
  CI's browser check is the full one), and publishes it as `docs/index.html`; the
  reports keep the bucket's root, and each upload deletes only under its own
  prefix. Last, the asset `dashboards/portal` (`deps` on `docs`) builds the
  portal ([ADR-0066](../../docs/adr/0066-each-project-a-page-with-its-finding.md)):
  `lagom_orchestration/portal/` reads `data/portal/` (the registries, the page
  templates, the look and the fonts), the image's dbt manifest, and from the
  instance each job's runs, each check's last result and each gold table's rows
  and newest data. It draws the portal's boards with `dct` as SVG, checks them
  against gold, renders static pages that load nothing from another host, and
  publishes them under `portal/`, each object with the type of its extension. A failed
  run is covered by `run_failure_alarm`.
- `source_freshness`, hourly at :50 UTC: check dbt sources with declared
  freshness thresholds, through the `lake_read_only` target with the catalog
  reader and the lake's read token (`READER_ENV`). A source measured by dlt's
  `_dlt_load_id` (Open-Meteo's previous runs and ERA5) is reported as `newest load
  (a load time, not an hour of data)`.

See the [observability contract](../../docs/data.md#observability-contract)
for the tags and materialization metadata. The implicit asset job used by
Dagster for ad hoc asset selections has no single project tag.

The `usgs`, `lake_maintenance` and `dashboards` jobs carry the tag `lagom/pipeline: usgs`,
and the two Open-Meteo jobs `lagom/pipeline: open_meteo`. The run queue limits each value
to one run at a time (so the render waits for the pipeline, the live and history runs, which
save the same dlt state, never overlap, and the budget does not change: the queue also
runs one run at a time of any job), and a `dagster-k8s/config` tag with the memory of the run's Pod
(`RUN_RESOURCES`) and the Secrets it gets (`WRITER_ENV`, below). Without it a run would inherit the code server's, which is
about half of what a run needs. Prod's Application declares
the same request for the budget check, and the tests fail if they differ.
Steps run in the run's own process (`in_process_executor`); dbt is still a
process of its own.

A run launched with the tag `lagom/dbt-full-refresh: true` makes its `dbt build` a
`--full-refresh`: the one way to rebuild `fct_conditions_hourly` whole, which needs more memory than
a run has. No job or schedule sets it; the
[runbook](../../docs/runbook.md#the-open-meteo-jobs) says how to launch it. The history's
restart tag, `lagom/open-meteo-restart: true`, makes the build a `--full-refresh` too: the
restart drops bronze's earlier hours, which an incremental build would keep in gold.

**The alarm** ([ADR-0062](../../docs/adr/0062-healthchecks-watches-the-platform-and-pipelines-report-to-telegram.md)).
Two sensors for the alarm run in the code server, both `RUNNING` from the start (a test
asserts it: a sensor that is off sends nothing), and they message the
operator's Telegram chat through the bot Grafana uses (`telegram.py`):

- `run_failure_alarm`, after any failed run in this code location: the job,
  the run ID and the error, redacted (`redact.py`) and cut to Telegram's
  limit, keeping both ends. `source_freshness` reports stale sources this way.
- `daily_run_summary`, once a day after 21:00 UTC: each job in `JOBS`
  (`definitions.py`) with its successes and failures of the last 24 hours, and
  the jobs with no success named first (`run_summary.py`). A job added to
  `JOBS` appears with no other change.

Each message is tried three times, with a 10-second timeout, and then raises,
so the sensor's tick fails and shows in the UI. Dagster still moves past the
run that tick was for, so a failure message that could not be sent is not
retried later: the failed tick is the only trace.

Healthchecks.io is not called from here: Grafana's Watchdog rule pings it, so
it reports the platform going silent ([Pipeline heartbeat](../../docs/runbook.md#pipeline-heartbeat)).

The bot's token is a secret: it sits in the API's URL. It is read with the
chat's ID when the code location loads, and **the code location does not load
without them**. Nothing prints it: a failed call reports only the error's
class, the HTTP status or Telegram's refusal. The Pod's log level stays at INFO
or above, because `urllib3`'s debug lines carry the URL's path.

**Where it is set:** prod's values give the code server `TELEGRAM_BOT_TOKEN`
and `TELEGRAM_CHAT_ID` from the Secret `dagster-telegram`. An image is never
pinned where the values do not set what it reads.
Run Pods import this same module, so they too refuse to load without the
variable. They receive it with the rest of the code server's environment, as
ADR-0033 decision 5 records.

A third sensor, `stage_metrics`, sends nothing to a person. Every minute it reads the
runs that finished since its cursor and pushes what they measured to VictoriaMetrics
([the metrics](../../docs/data.md#metrics-in-victoriametrics)). Its cursor moves only once
the samples are stored, so a push that fails fails the tick and is sent again on the next
one. The first ticks send the last 7 days, ten runs at a time.

**Configuration** comes from the environment. The code server's, which every
run Pod inherits, holds what is not secret and differs by environment, plus the
ping URL. The credentials are not there: each job names the Secrets it needs in
its own tag, and a run's Pod gets the two lists together
([ADR-0044](../../docs/adr/0044-per-job-credentials-and-the-dashboards-publishing-path.md)).

| Variable | Set by | For |
|---|---|---|
| `DESTINATION__DUCKLAKE__CREDENTIALS__*` (`DUCKLAKE_NAME`, `METADATA_SCHEMA`, `STORAGE__BUCKET_URL`, `REGION_NAME`) | the environment's values | dlt's DuckLake destination: what is not secret |
| `LAGOM_LAKE_DATA_PATH`, `LAGOM_LAKE_METADATA_SCHEMA`, `PGSSLMODE` | the environment's values | the lake's bucket and schema, for dbt and maintenance |
| `LAGOM_DUCKDB_MEMORY_LIMIT` | the `open_meteo_history` job's `dagster-k8s/config` tag (512MB), and a run's tag for a full refresh | DuckDB's memory limit in dbt's builds and in the lake maintenance; 256MB when unset ([warehouse](../warehouse/README.md#the-open-meteo-models)) |
| `LAGOM_ENVIRONMENT` | prod's values (`prod`); `dev` for a local run | the environment's name, which no other variable gives: the Open-Meteo asset and the maintenance step read it, and fail naming it if it is missing or unknown. The code location loads without it, so `usgs` is unaffected |
| `VICTORIAMETRICS_URL` | prod's values | where the sensor `stage_metrics` pushes, inside the cluster and with no credential; its ticks fail, naming the variable, if it is missing |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | prod's values, from the Secret `dagster-telegram` | the bot and chat the alarm messages (the token is a secret): required by the code location, so every run Pod holds them (ADR-0033 decision 5) |
| `LAGOM_DASHBOARDS_BUCKET` | the environment's values | the bucket the pages are published to (`lagom-prod-dashboards`) |
| `DLT_USE_JSON` | the image (`simplejson`) | dlt's JSON library: `orjson`, its default, has open advisories and no fixed release ([#241](https://github.com/FilipeFantini/lagom/issues/241)). The two load the same rows |
| `PG_URI` | the writing jobs' tags (`WRITER_ENV`) | the catalog as its owner, `lagom`, host `postgres-rw`, no password |
| `PGPASSWORD` | the writing jobs' tags, from `postgres-app` | the owner's password, read by libpq: no connection string has it, so an error that repeats one does not show it |
| `LAGOM_R2_ACCESS_KEY_ID`, `LAGOM_R2_SECRET_ACCESS_KEY`, `LAGOM_R2_ENDPOINT` | each job's tag, from `r2-lake` | the environment's R2 write token |
| `DESTINATION__DUCKLAKE__CREDENTIALS__CATALOG` and `…__STORAGE__CREDENTIALS__*`, `LAGOM_LAKE_CATALOG` | each job's tag | composed from the variables above with `$(NAME)`, so they sit below them in the tag |

| `PGPASSWORD` | the dashboards and freshness job tags (`READER_ENV`), from `lake-reader-credentials` | the read-only role's password, read by libpq: the catalog string has none |
| `LAGOM_LAKE_CATALOG` | the dashboards and freshness job tags | the catalog as `lake_reader`, host `postgres-rw`, no password |
| `LAGOM_R2_*` | the dashboards and freshness job tags, from `r2-lake-reader` | a read-only R2 token on the lake (same names as the writers') |
| `LAGOM_DASHBOARDS_ACCESS_KEY_ID`, `…_SECRET_ACCESS_KEY`, `…_ENDPOINT` | the `dashboards` job's tag, from `r2-dashboards` | a token for the dashboards bucket only; `dct` never sees it |

A run that belongs to no job of ours (the implicit asset job, from the asset
catalog) has no tag and so no credentials.

**Run it locally** against a DuckLake on disk, with no R2 and no secret. dlt
honours a metadata schema only for a SQL catalog, so a local file uses
`main`:

```bash
cd data/orchestration && T=$(mktemp -d) && export PYTHONPATH=$PWD/../..:. HOME=$T DAGSTER_HOME=$T DLT_DATA_DIR=$T/dlt DBT_LOG_PATH=$T/dbt-logs \
  DESTINATION__DUCKLAKE__CREDENTIALS__CATALOG="duckdb:///$T/catalog.duckdb" DESTINATION__DUCKLAKE__CREDENTIALS__STORAGE__BUCKET_URL="$T/data" \
  DESTINATION__DUCKLAKE__CREDENTIALS__DUCKLAKE_NAME=lagom DESTINATION__DUCKLAKE__CREDENTIALS__METADATA_SCHEMA=main \
  LAGOM_LAKE_CATALOG="ducklake:$T/catalog.duckdb" LAGOM_LAKE_DATA_PATH="$T/data/" LAGOM_LAKE_METADATA_SCHEMA=main \
  LAGOM_R2_ACCESS_KEY_ID=unused LAGOM_R2_SECRET_ACCESS_KEY=unused LAGOM_R2_ENDPOINT=https://unused.invalid
uv run dbt parse --project-dir ../warehouse --profiles-dir ../warehouse --target lake --quiet
uv run dagster job execute -m lagom_orchestration.definitions -j usgs
rm -rf "$T"
```

The command above needs the bot's variables too, because the code location
does not load without them: add `TELEGRAM_BOT_TOKEN=1:local TELEGRAM_CHAT_ID=0`
to the `export` line, and `LAGOM_ENVIRONMENT=dev` for an Open-Meteo job or the
maintenance (the five `dev` cities, 7 days of forecasts). A placeholder token
is refused by Telegram, so nothing is sent; and
the sensors only run under the daemon, which this command does not start.

On the operator's Mac, 2026-10-28: 9,878 events loaded, dbt `PASS=33`, in 35 s,
with a peak of 356 MiB for the whole process.

**DuckDB is pinned below 2.0.** DuckDB 2.0 removes `Relation.fetchone()`,
which dlt 1.31 calls.

**The `dashboards` dependency group** holds `dbt-charts` (`dct`), the renderer
of [`data/dashboards/`](../dashboards/README.md)
([ADR-0040](../../docs/adr/0040-dbt-charts-for-the-dashboards.md)). It is not in
`dependencies`, so a test run does not install it; the image asks for it
(`uv sync --locked --no-dev --group dashboards`) because the `dashboards` job
renders in it, and CI and a local render ask with `--group dashboards`. It
added 18 packages to the lock and changed none; DuckDB stays at 1.5.6. The
image grew by about 237 MiB unpacked (1,376 to 1,612 MiB, measured locally on
2026-11-14). `botocore`, for the upload, is declared in `dependencies`: dlt's
s3 extra already brought it, so it adds nothing.
