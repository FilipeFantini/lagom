# Data

Lagom processes public data in batches. The operator leads decisions about
sources, models, contracts and reports. Agents implement those decisions and
bring options with trade-offs. For the node, deployment, credentials and
limits, see [Platform](platform.md).

```mermaid
flowchart LR
    source["USGS earthquake API"] --> dlt["dlt ingestion"]
    weather["Open-Meteo weather and air quality APIs"] --> dlt
    dlt --> bronze["Bronze · typed source records"]
    bronze --> dbt["dbt on DuckDB"]
    dbt --> silver["Silver · latest revision per event, or bronze typed as views"]
    silver --> gold["Gold · earthquakes and daily counts; city conditions and forecasts"]
    gold --> verdicts["Endurance verdicts · the rule engine on each forecast issue"]
    silver --> verdicts
    verdicts --> lakeTables["Gold · two DuckLake tables written in Python"]
    gold --> charts["dbt Charts"]
    charts --> pages["Static pages in R2"]
```

## Ingestion — dlt

dlt is a Python library that runs inside a job. Its REST source reads a
declarative configuration for endpoints, pagination and the cursor. The
cursor is the checkpoint for incremental extraction. It persists with the
destination so the next run can pick up where the previous load ended.

The United States Geological Survey (USGS) is the first source. Bronze keeps
distinct revisions by source event ID and update timestamp. The
[source documentation](../data/sources/usgs/README.md) describes the write
disposition, API window, backfills, input checks and replay limits.

Open-Meteo is the second ([ADR-0057](adr/0057-outdoor-endurance-monitor.md)).
Its pipeline is a Python loop rather than the REST source, because the API
answers in columns, and it keeps its backfill progress in dlt's state. Bronze
holds forecasts as issued, air quality, and two histories from 2025-12-01 (twelve
months, so every season): the weather model's own value for each hour (Previous Runs,
day 0) and ERA5. Forecast reliability, and so the earlier leads of Previous Runs, left
the scope on 2026-12-13 ([ADR-0057](adr/0057-outdoor-endurance-monitor.md), amendment).
A run tagged `lagom/open-meteo-restart` restarts the history
([runbook](runbook.md#the-open-meteo-jobs)). The
[source documentation](../data/sources/open_meteo/README.md) describes the keys,
the call budget, the backfill and the replay limits. Dagster runs it as two jobs, `open_meteo_live`
and `open_meteo_history` ([jobs](#orchestration--dagster-jobs)); the environment picks its cities
(203 in prod, the 5 of the `dev` subset in a local run) and how long it keeps the forecasts it
fetched (30 and 7 days).

## Storage — DuckLake on R2

DuckDB is the query engine. DuckLake is the table format. Its catalog in
Postgres tracks the schema, snapshots and files that make up each version of a
table. The files live in R2 (Cloudflare's object storage) as Parquet, a
column-oriented file format. Committing a catalog transaction makes a set of
file changes visible together. Compute runs inside jobs and then releases its
memory. The catalog stays resident and is part of
[Postgres recovery](platform.md#backups).

Prod runs USGS and Open-Meteo on DuckLake, with its catalog in Postgres and its files in its
bucket. On 2026-12-01 Open-Meteo held about 80 MB of the then staging lake, its backfill
complete for 5 cities, dlt's staging copies included. Scaled to prod's 203 cities, that is
about 3 GB, and about 7.4 GB in the account against R2's free 10 GB (4.2 GB that day, from
Cloudflare's bucket list). Local development uses the same format with the catalog in a file
and the data in a directory, and no R2
([ADR-0060](adr/0060-one-environment-merge-to-prod.md),
[warehouse targets](../data/warehouse/README.md#targets),
[ADR-0023](adr/0023-sme-stack-duckdb-on-ducklake.md),
[ADR-0026](adr/0026-dagster-one-instance-per-environment.md)).

## Transformation — dbt

dbt runs SQL models in dependency order and checks their output. Dagster
runs `dbt build` on the `lake` target after ingestion. Bronze is the
typed source record, silver selects and standardizes the current revision,
and gold publishes the interface consumers read. Gold has enforced
contracts, which specify column names and types. The lake has no other
schema: bronze, silver, gold, and `seeds` for dbt's reference tables. A
Python asset that writes a table puts it in the layer its data belongs to,
and `test_lake_schemas.py` fails on any other name
([ADR-0064](adr/0064-every-lake-schema-is-a-layer.md)). USGS publishes
`fct_earthquakes` and `agg_earthquakes_daily_region`. See the
[warehouse decisions and tests](../data/warehouse/README.md#what-the-models-decide).

Open-Meteo's silver is a set of views over bronze, row for row, and its gold has six
tables: `dim_endurance_city`, `fct_conditions_hourly` (the history, one row per city and hour)
and `fct_forecast_hourly` (each city's newest forecast), and three over the verdicts of the
rule engine, described [below](#endurance-verdicts): `dim_endurance_rule`,
`fct_endurance_verdict_hourly` and `fct_endurance_window`. The city dimension carries each
city's Köppen climate class and the ACSM heat region it gives, and the endurance rule set is
a seed of the warehouse ([ADR-0058](adr/0058-the-endurance-rule-set.md)). The
[warehouse documentation](../data/warehouse/README.md#the-open-meteo-models) explains the
views, the null policy and the hard limits that fail a build.

### Endurance verdicts

The last step of an `open_meteo_live` run, the Dagster asset `endurance/verdicts`, runs after
the dbt step and applies the endurance rule engine
([ADR-0058](adr/0058-the-endurance-rule-set.md)) to each city's newest forecast issue, the rows
of `fct_forecast_hourly`. It judges every hour for models A and B and for running and cycling,
and writes the result to two DuckLake tables in gold
([ADR-0064](adr/0064-every-lake-schema-is-a-layer.md)). They are the engine's output, so they
belong to gold, but Python writes them, not dbt, so they are not models: the gold models below
read them as a dbt source (`_endurance__sources.yml`), and the Endurance page reads those models,
not the tables. A table written by Python in gold is named for its project, with no `dim_` or
`fct_` prefix, which is kept for dbt's models.

- `endurance_verdict_by_issue`: one row for each city, issue, hour, model and sport, 4 verdicts for each
  city and hour. The columns are the key (`city_id`, `issued_at`, `valid_at`, `model`,
  `sport`), the `level` (`favourable`, `caution`, `unfavourable`, or null when not judged), the
  `deciding_rules` and `unjudged_rules` that explain it, the `rule_version`, one double column
  for each variable of the rule seed (WBGT, US AQI, wind chill, rain, UV, wind and gusts, null
  where the model's rules do not use it or an input is missing) and `computed_at`.
- `endurance_verdict_kept`: the same columns and a `horizon`, one row for each city, hour, model, sport and
  horizon. It is permanent, and holds each hour's `final` verdict (from the newest issue at or
  before the hour) and `day_before` verdict (from the newest issue at or before 24 hours
  earlier): what phase 3 and the pages compare with what was observed.

**Gold over the verdicts.** Three models, built by the same run after the verdict step (the
source maps both tables to the asset `endurance/verdicts`, so Dagster orders them after it):

- `dim_endurance_rule`: one row for each row of the rule seed, with its limit and citation, and
  `in_model_a`, whether model A applies the rule (every input is a conventional variable),
  computed in SQL from `inputs`. A test of the orchestration project fails if the SQL and the
  engine's `RuleSet.for_model("A")` disagree.
- `fct_endurance_verdict_hourly`: the verdicts of each city's newest issue, chosen by the
  largest `issued_at` of the city as `fct_forecast_hourly` does, with no clock: one row for each
  city, hour, model and sport. `reconcile_verdicts_vs_forecast` fails the build unless each
  city's verdicts are of the forecast's issue, four for each of its hours, none missing.
- `fct_endurance_window`: the favourable windows of that issue, a window being a maximal run of
  consecutive hours whose level is favourable, for one city, model and sport (`window_start`,
  `window_end` exclusive, `hours`), found by gaps and islands.

Both come from one transaction, so a rerun of the same issue gives the same rows. The air quality's
windows read the 12 hours before the issue, which the step takes from silver, judges and does not
store. A run fails if `fct_forecast_hourly` is empty, or a city has no heat region, instead of
storing nothing. The step logs the verdicts by model and level, the hours whose WBGT did not
converge, and the run's memory peak.

**Retention.** `lake_maintenance` deletes the `endurance_verdict_by_issue` rows of the issues older than the
forecasts' retention (30 days in prod, 7 in a local run), by the same cut-off, and never touches
`endurance_verdict_kept`. At 203 cities one issue is 203 cities by 168 hours by 4 verdicts, 136,416 rows,
and a run makes 12 a day. On a Mac, against a synthetic lake on disk at that size
(2026-12-05), the step took 2.3 seconds and about 260 MiB of resident memory over the
process's imports; the Pod's peak and the tables' growth in R2 are not measured yet. The
first runs in prod give them (`memory peak` in the run's log, the lake's size in
Cloudflare).

Gold holds earthquakes that have a magnitude. USGS now and then publishes
one without; it stays in silver, and a warning test counts it on every build
(see [what the models decide](../data/warehouse/README.md#what-the-models-decide)).

Reconciliation checks expected relationships between layers. For example,
the number of silver rows equals the number of distinct bronze event IDs,
and the sum of daily earthquake counts equals the number of gold facts.
CI builds the lake from a fixed bronze fixture. The checks in real runs
also reconcile data read from the environment's lake. Freshness checks
compare bronze with the clock via a separate `dbt source freshness` command.
See [warehouse tests](../data/warehouse/README.md#tests) for thresholds and
exact coverage, and the [engineering protocol](engineering-protocol.md#16-data-platform-engineering)
for requirements that apply to every source.

### The endurance study

The `endurance_study` job ([ADR-0065](adr/0065-the-endurance-study-computed-whole-every-day.md))
judges the last 365 days of `fct_conditions_hourly` with the same rule engine and replaces two
gold tables in one transaction, `endurance_study_profile` and `endurance_study_reduction`. Two
models give them a contract and tests:

- `fct_endurance_study_profile`: one row for each city, sport, local month and local hour, with
  counts of hours: approved by A, approved or restricted by B, and restricted by each cause
  (heat, air, sun, wind, rain, cold). An hour can have more than one cause.
- `fct_endurance_study_reduction`: one row for each city and number of principal components, over
  the test months (March, July, November): how often the reduced model C gives B's level. The
  row with 0 components is model A.

They hold counts, not shares: add them before dividing. `reconcile_study_vs_conditions` fails
unless every hour of the year is counted once, and `reduction_with_every_component_is_model_b`
unless C equals B when no component is dropped.

## Orchestration — Dagster jobs

An asset describes a dataset the platform produces. Dagster uses asset
dependencies to order the work and record lineage (which input produced which
output). It launches work in Kubernetes jobs, while Dagster's own state is
kept in Postgres. The [deployment](platform.md#dagsters-deployment) explains
the run slot and the namespace's isolation. The
[code location](../data/orchestration/README.md) bundles the pipelines and
warehouse project into one image.

| Job | Trigger (UTC) | Work |
|---|---|---|
| `usgs` | At 06:00 and 18:00 | Ingest USGS revisions, then build and test silver and gold |
| `open_meteo_live` | Every two hours at :20 (`20 */2 * * *`) | Load the newest weather forecasts for the environment's cities, and air quality at 10:20 and 22:20 (and on any run while its table has no rows); then build the cities', the forecast's and the rules' models, then judge the new forecast issue and store its [verdicts](#endurance-verdicts), then build the models over them |
| `open_meteo_history` | Daily at 03:40 | Load past days within 3,000 weighted calls (a backfill of about nine days from 2025-12-01, then about one request a week per city); then build the history models, only if it loaded something. Stopped after an hour, not the 25 minutes of every other run. A run launched by hand with the tag `lagom/open-meteo-restart` drops the Open-Meteo tables and the progress first, and builds the history models whole |
| `endurance_study` | Daily at 05:05 | Judge the last 365 days of every city and store the [study](#the-endurance-study), then build and test its two models. Stopped after an hour |
| `lake_maintenance` | Daily at 04:15 | Delete the Open-Meteo forecast issues and their hourly verdicts past the environment's retention (30 days in prod, 7 in a local run), compact small files, expire snapshots older than seven days, delete unreferenced files and refresh the catalog reader's grants |
| `dashboards` | After a successful `usgs` run | Render, reconcile and publish reports, then dbt's documentation, then the portal |
| `source_freshness` | Hourly at :50 | Read the lake and check every dbt source with a freshness threshold, including the verdicts |

The Open-Meteo jobs take their turn in the same run slot, under a pipeline tag of their own
(`open_meteo`, one at a time, since both save the same dlt state), and use the same
resources and credentials as `usgs`. Open-Meteo's free tier allows 10,000 weighted calls a
day and 300,000 a month, per IP address: the live runs cost
about 5,535 a day in prod and the history budget adds at most 3,000, so a day stays under
10,000 and a month under 300,000 ([source](../data/sources/open_meteo/README.md#the-call-budget)).
A second history run on the same day, launched by hand, would pass the daily limit (runbook,
*Watch the backfill*).
The [runbook](runbook.md#the-open-meteo-jobs) says how to operate them.

The [pipeline heartbeat](runbook.md#pipeline-heartbeat) verifies that runs keep
succeeding. A failure sends its job, run identifier and redacted error to the
operator's Telegram chat at once, and a daily summary lists each job's runs
([ADR-0062](adr/0062-healthchecks-watches-the-platform-and-pipelines-report-to-telegram.md)). The writer jobs still share the catalog owner's
role and one write token for the environment's lake. No job's connection string holds
a password. See
[ADR-0044](adr/0044-per-job-credentials-and-the-dashboards-publishing-path.md)
for the per-job credential design and the remaining boundaries.

### Observability contract

Each declared job has a `lagom/project` tag: `usgs` for the earthquake
pipeline and boards, `endurance` for the weather and verdict pipeline, and
`platform` for shared maintenance and freshness. Each asset has a
`lagom/stage` tag: `ingest`, `transform`, `verdict`, `publish`, or
`maintenance`. dbt data tests appear as checks on their assets in Dagster,
the `test` stage. The freshness and maintenance steps also declare their
stage on the ops (Dagster's executable steps).

| Materialization | `rows` | `watermark` (newest timestamp, UTC) |
|---|---|---|
| USGS bronze | Rows normalized for the load | Earthquake event time, when the run loaded rows |
| Open-Meteo bronze | Rows normalized per table, including zero on a skipped fetch | Forecast issue time, air-quality fetch time, or previous-runs and ERA5 valid time, when the run loaded rows for the table |
| Gold tables | Exact table count after the dbt step | Earthquake event time, conditions valid time, or forecast and verdict issue time, declared per model |
| Endurance verdicts | Hourly verdict rows written for the selected issues | Latest issue used in the write |
| Endurance study | Rows of each of its two tables | Last hour of the year studied |

Cities and rule dimensions have no event timestamp. Silver, seeds, and
publication report their step and materialization events without row
measurements. The measurements for successful dbt steps are read after dbt
releases the catalog; a failed invocation still reports the models and
checks it completed. Normalized rows are a load count, while gold counts
cover the whole resulting table after an incremental build.

The hourly freshness run shares the existing run slot and uses the
read-only lake login and token. It checks the source definitions without
waiting for a successful ingest. The thresholds follow the jobs' cadence
and data availability ([warehouse tests](../data/warehouse/README.md#tests)).
dbt warnings keep the run green; an error or missing result fails it through
the [pipeline heartbeat](runbook.md#pipeline-heartbeat). The run compares
results with the dbt manifest, so the alert names a source even when dbt
omits it from the results file.

### Metrics in VictoriaMetrics

After each finished run of any job, a sensor in the code server
(`stage_metrics`) reads what Dagster recorded and pushes it to VictoriaMetrics,
the time-series database Grafana reads
([ADR-0059](adr/0059-observability-every-stage-and-the-node.md), decision 7).
Grafana's *Overview* and *Pipelines* draw it. Every sample has the run's end as
its time.

| Metric | Value | Labels besides `env`, `project`, `job` |
|---|---|---|
| `lagom_run_success` | 1 succeeded, 0 failed or cancelled | |
| `lagom_run_duration_seconds` | start to end, without the wait for the run slot | |
| `lagom_step_success`, `lagom_step_duration_seconds` | as for the run; a step cut short with its run is 0 and has no duration | `step`, `stage` |
| `lagom_asset_rows` | the materialization's `rows` | `asset`, `stage` |
| `lagom_asset_watermark_timestamp_seconds` | its `watermark`, in seconds since 1970 | `asset`, `stage` |
| `lagom_asset_materialized_timestamp_seconds` | when it was materialized | `asset`, `stage` |
| `lagom_check_result` | 0 passed, 1 only warned, 2 failed | `asset`, `check` |

What a run did not measure has no sample. The run's ID is never a label, since
each run would add series that never end; Dagster has the run. The names come
from the tags and events, so a new project appears with no change here or in
the dashboards.

A run leaves one sample, hours from the next, so a query needs a window:
`last_over_time(lagom_run_success[7d])` is each job's last result. VictoriaMetrics
answers a push with 204 even for a line it cannot read, and counts it in
`vm_rows_invalid_total{type="prometheus"}`.

## Dashboards and publication

[dbt Charts](../data/dashboards/README.md) defines boards in YAML over gold.
The render job validates queries against the lake, reconciles the rendered
data with gold, and requires one build timestamp per page before it publishes
the self-contained HTML to the environment's bucket. A failed validation
stops publication, and the build timestamp lets readers see the age of the
previous page.

The portal is the job's last step and the host's entry
([ADR-0063](adr/0063-the-portal-every-project-and-tool-one-click-away.md),
[ADR-0066](adr/0066-each-project-a-page-with-its-finding.md)). Every page has the same frame, with
the operator's tools and the documentation as icons and the projects in a bar:

- the **first page** has one finding for each project and whether the jobs are working;
- a **project's page** answers its question. Endurance and Earthquakes have their own; a project
  without one gets its question, its reports and its gold tables;
- the **platform page** shows how a number gets to a page: the jobs in plain words with their last
  runs, the checks, and each gold table's rows and newest data, each linked to dbt's documentation.

The pages are templates in [`data/portal/pages/`](../data/portal/pages/_desk.html.j2). Their charts and
figures come from the boards of the same name, `index`, `endurance` and `seismic`, which the step draws as SVG
and compares with gold as it does the reports. The jobs' state, the checks and the tables' sizes come
from Dagster's records, as counts and times only. Every sentence with a number or a finding is
computed from those when the page is built. The registries in `data/portal/`, which CI holds complete,
name the projects, the jobs and the tools.

The **Endurance page** reads `fct_endurance_study_profile`, `fct_endurance_study_reduction`,
`fct_endurance_verdict_hourly` and `dim_endurance_city`. It shows how often an ordinary forecast (model
A) approves an hour that every rule (model B) restricts; for each city its best hour, its best month
and what holds it back; the 48 hours after the newest forecast; and what is left of the advice when
the inputs are reduced (model C). How to read it:

- the figures are for running, except the column that says cycling, and night hours count;
- a city whose best hour is good on fewer than 5 % of days has no good hour, and shows the one that is
  least often "better not";
- an hour restricted by two causes counts for both;
- the charts draw 24 cities of contrasting climates; the figures and the table use every city;
- the levels are for a healthy, recreational adult who is not acclimatized. The wind limits are
  Lagom's own mapping of the Beaufort scale, and NowCast, defined for observed series, is applied to
  a forecast by assumption. An hour not judged is never counted as good.

The **Earthquakes page** reads `fct_earthquakes`, over the last 30 UTC days up to the newest
earthquake. It shows the share of the month's energy the strongest released, the plates from above
and from the side, what people reported, the days after the strongest, and where the small ones are
recorded. How to read it:

- energy grows 10^1.5 times for each whole magnitude. The page uses it for shares only;
- "nearby" is within 200 km of the strongest, on a great circle. It does not say which are
  aftershocks. A day counts 24 hours from the strongest, and only whole days are drawn;
- under magnitude 4 the count shows where the instruments are: USGS records small earthquakes mostly
  in the United States;
- USGS writes the same region as `CA` and as `California`. The page adds them; gold keeps both.

dbt's documentation is the job's second step: `dbt docs generate --static`
writes one page, with the manifest and the catalog (each table's columns, read
from the lake read-only) embedded, and it is published as `docs/index.html` in
the same bucket ([ADR-0056](adr/0056-the-data-console.md)). Its front page is
the `__overview__` docs block in
[`data/warehouse/models/overview.md`](../data/warehouse/models/overview.md),
which presents Lagom and links to [ofantini.com](https://ofantini.com) and the
repository; it names no source, so a new source needs no edit there. dbt's
static page names its icon by a template that was never built, which a browser
requests and gets a 404, so the job replaces that tag with the site's icon
embedded as a `data:` URL; it fails if dbt's tag is not there exactly once,
which a dbt upgrade shows first in CI. R2's custom domain serves no index
document, so a redirect rule in the Cloudflare zone sends `/` and `/docs/` to
the documentation page ([runbook](runbook.md#the-dashboards-publishing-path)). The reports stay at
the bucket's root, so their addresses do not change. Each kind of page owns a
prefix, and a publication lists and deletes only the `.html` keys directly
under its own: the reports' listing is delimited at the root, so it never sees
`docs/`, and the documentation never touches a report. Reports upload first, so
a documentation failure leaves them current. Before it uploads anything, the
job refuses a page that holds the value of a credential or endpoint the Pod
has. It refuses the documentation page, with the reason, when:

- usage statistics are on in the manifest or the page (`true` makes the page load
  a tracker from other hosts);
- the catalog has errors, or a model of the manifest has no columns in it;
- its markup loads a script, stylesheet, image or frame from another host,
  among the tags and attributes the check lists (read as markup, not searched
  as text: the page's script holds URLs that load nothing).

The markup check is a best-effort guard on the shape of dbt's page: it does not
cover every way a page can load something. The full check is in CI, which opens
every page in a real browser on the same pinned dbt version and fails on any
request the page causes to an origin other than the one serving it. The
browser's own requests are told apart by the net log's `initiator`, not by a
list of hosts.

The website at [ofantini.com](https://ofantini.com) presents the project and
links to the reports. Each report is served by R2, independently of the
cluster. The repository holds the reports' definitions and checks. The
[runbook](runbook.md#the-dashboards-publishing-path) covers publication and
verification. Decisions live in [ADR-0039](adr/0039-the-site-in-its-own-repository.md),
[ADR-0042](adr/0042-the-dashboards-return-to-dbt-charts.md) and
[ADR-0044](adr/0044-per-job-credentials-and-the-dashboards-publishing-path.md).

### Metadata contract

The documentation is as good as the metadata under it, so CI
(`dashboards (render)`, `lagom_orchestration.metadata_contract`) fails unless:

- every model in the `gold` schema has a description, an enforced contract and
  an owner (`meta.owner`);
- every board in `data/dashboards/charts` has an exposure named as its `id`,
  with a url and an owner, that depends on exactly the models the board reads
  with `ref()`, in its own file and in every file it `extends`.

The check names no source or model, so a new source's gold models and boards
meet the same rules without a change to it. The
[warehouse README](../data/warehouse/README.md#metadata-contract) says where
each is declared.

### Reader permissions

The dashboards job attaches DuckLake read-only. Its catalog login
`lake_reader` can connect to the catalog and read its metadata. The lake
token only reads the environment's lake bucket, and a separate token can
write the dashboards bucket. Catalog grants are renewed by maintenance,
and the render uses one worker to stay inside the login's connection limit.
The [catalog reader procedure](runbook.md#the-catalogs-read-only-role)
explains how to verify those grants.

### Memory of a run

Staging's `source_freshness` run on 2026-12-06 at 07:50 UTC took 26
seconds from Job start to completion. The container peaked at 629 MiB,
with zero memory limit hits or OOM kills in the Dagster log. All six
configured sources passed, including the hourly Endurance verdicts.

The budget counts one Dagster run at a time. Requests and limits
are recorded under [Resource budget](platform.md#resource-budget). The
dashboards render peaked at 804 MiB in staging against real data
([ADR-0046](adr/0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md)), and at 737 MiB
in prod on 2026-12-24, with the portal's boards. The first `endurance_study` run peaked at 986 MiB the
same day, in 5 minutes and 33 seconds. The [publishing procedure](runbook.md#the-dashboards-publishing-path)
shows how to read the process group's peak from the run log. The run logs the
container's peak (`memory peak of the run's container: N MiB`) after each
dashboards step, after each Open-Meteo load, after the dbt step that ends
a `usgs` or Open-Meteo run, and after the lake maintenance's compaction. That compaction was
OOM-killed on 2026-12-04 and 12-05 in prod, once the history had grown: its DuckDB had no
memory limit and took 80 % of the run's limit, then 1 GiB, beside the Dagster process. It now has dbt's
limit (256MB) and spill directory. Within that limit it still failed
([#206](https://github.com/FilipeFantini/lagom/issues/206)): DuckDB holds each part of a file
it uploads to R2 in memory, and its default part was 76.5 MiB, the allocation the error named.
The maintenance sets `s3_uploader_max_filesize` to 50GB, which gives 5 MiB parts, the
smallest S3 and R2 accept. Its merge leaves files of 64 MB or more alone, so its work follows
the day's new files and not the whole history ([#216](https://github.com/FilipeFantini/lagom/issues/216)),
and its log ends with the size of each table. It names each statement in the run's log before running it. The run's last such line is its whole peak; a
history run that made no request skips dbt and ends at its load. A second line splits that
peak: the run process's own resident peak, the largest finished subprocess's (dbt and its
DuckDB, after the dbt step), and how often the container reached its limit and had a process
OOM-killed (`memory.events`). The container's peak counts the page cache, which the kernel
takes back before it kills anything, so a peak at the limit with no kill is not by itself a
shortage: the resident peaks say how close the processes came. The subprocess figure is an
upper bound: Linux starts a subprocess from the parent's memory, so it is never below the run
process's peak at the time dbt started, and it says something of dbt alone only when it is
above that. The peak is a
running maximum, so a step
that stays below the earlier one leaves it unchanged. In staging's first run
with dbt's documentation (2026-11-20, against real data), the peak was 736 MiB
after the reports and still 736 MiB after the documentation: the
documentation step, catalog generation included, stayed below the render
([#152](https://github.com/FilipeFantini/lagom/issues/152)).

The Open-Meteo history table is the largest in the platform: about 1.8 million rows by 37
columns in prod a year after its start on 2025-12-01 (it held about 5 million when the
history started from 2024-02-01, and the figures below are from then), and incremental, so
a run builds only the keys loaded since the last build. Measured against synthetic bronze at prod size in a container limited to 1 GiB, running
the Dagster job (2026-11-28; HTTP mocked, local lake, not R2): one day's history batch peaks at
791 MiB of anonymous memory with DuckDB limited to 256 MiB and 188 MiB of spill under `/tmp`,
and the live job at 735 MiB.

On real data the runs log their container's peak, which counts page cache as well as
anonymous memory, so it is not directly comparable with the figures above:

| Run (real data) | Duration | Peak after the load | Peak after dbt |
|---|---|---|---|
| Live, staging, 5 cities (28 runs, 2026-11-29 to 12-01) | about 31 s | 490–508 MiB | 694–768 MiB |
| Live, prod, 203 cities (10 runs, 2026-12-01 to 12-02) | about 2 min (2.8 min with air quality) | 636 MiB | 736–776 MiB |
| History, staging, a full 3,000-call budget (2026-11-30) | 21 min | 865 MiB | 932 MiB |
| History, prod, a full 3,000-call budget (2026-12-02) | 27.7 min | 776 MiB | **1,024 MiB, the whole limit** |

By 2026-12-24 a live run in prod peaked at 980 MiB (its process 552 MiB, dbt's 583 MiB), and
the maintenance had reached 957 MiB on 12-08, so every run's limit went from 1 GiB to 1.5 GiB
over the same request. The figures above were taken under 1 GiB.

The prod history run was not killed: at the limit the kernel reclaims page cache before it
kills, so how much anonymous memory dbt held is not known. `fct_conditions_hourly` grows with
each run of the backfill, so this is the run to watch. If one is OOM-killed, the loads it
committed stay and the next run resumes, and the choices are DuckDB's memory limit for that
run, a larger limit for history runs (a budget change), or a smaller daily budget (a longer
backfill). The first two were taken after prod's runs of 2026-12-14 and 12-15 failed in dbt,
with DuckDB out of memory at 256MB building this table: the load had left the run's process
at 712 MiB resident (2026-12-15, 618,317 rows). A history run got a 1.5 GiB limit over
the same 768 MiB request, and DuckDB 512MB. Its container then peaked at 1,403 MiB
(2026-12-16, after two failed days, dbt's process at 937 MiB) and 1,191 MiB (12-17), so the
limit is now 2 GiB; DuckDB stays at 512MB. In prod a request to Previous Runs took about 5.6 s, against about 1 s in the
retired staging,
so a full budget took longer than the 25 minutes every run had, and the history job's stop is
an hour ([runbook](runbook.md#the-open-meteo-jobs)). Those requests asked Previous Runs for 52
variables, its leads included; since 2026-12-13 they ask for 17, so a full budget holds about
1,830 requests instead of about 1,070, and the first runs after the restart measure the new
duration (not measured yet). A full refresh of the table needs about 1.6 to 1.8 GiB and is not run in a run Pod
([runbook](runbook.md#the-open-meteo-jobs),
[warehouse](../data/warehouse/README.md#the-open-meteo-models)); the one exception is the
restart's own, which rebuilds the table from that run's load alone, about 200,000 rows.
A local lake with the 5 `dev` cities is 40 times smaller.

## Add a project

A project is a question answered from one or more sources, on the shared
stack: its ingestion, its tables, its reports, its jobs, and everything that
watches them. Follow these steps in order. The last column says what fails
when a step is skipped. A step marked *review* has no automatic check: the
reviewer looks for it.

| # | Step | Where | Enforced by |
|---|---|---|---|
| 1 | Agree the question, the source, its terms (licence, quota, replay limits), the data contract and the freshness target with the operator. A lasting choice gets a decision record. | `docs/adr/` | review |
| 2 | Ingest with dlt: cursor, key, write disposition, the credentials it needs, quota pacing and bounded retries. | `data/sources/<source>/` | the source's tests |
| 3 | Declare bronze as a dbt source, with freshness thresholds that follow the job's cadence. | `data/warehouse/models/staging/<source>/` | `source_freshness` hourly, then a Telegram message |
| 4 | Build silver and gold under `models/marts/<project>/`. Every gold model has a description, an enforced contract and `meta.owner`. Add reconciliation and boundary tests, and fixtures with malformed and edge rows. A table a Python asset writes goes in the layer it belongs to, never a schema of its own. | `data/warehouse/` | the metadata contract (CI, `dashboards (render)`), `dbt build` in CI, `test_lake_schemas.py` |
| 5 | A report is a dbt Charts board and an exposure of the same name, with a url, an owner and exactly the models the board reads. | `data/dashboards/charts/`, `models/marts/<project>/_<project>__exposures.yml` | the metadata contract, `check_boards.py` |
| 6 | Register the assets: each with a `lagom/stage` tag, and the ingest and gold ones reporting `rows` and `watermark` ([Observability contract](#observability-contract)). | `data/orchestration/` | `test_jobs_and_schedules` (tags) |
| 7 | Define the job with its `lagom/project` tag and a run tag for the queue. Add it to `JOBS`, with its schedule and its resources (request, limit, deadline). | `lagom_orchestration/definitions.py` | `test_definitions.py` (resources, queue, schedules) |
| 8 | Alerts and the daily summary need nothing more. A failed run messages Telegram, and the summary lists every job in `JOBS` ([ADR-0062](adr/0062-healthchecks-watches-the-platform-and-pipelines-report-to-telegram.md)). | — | `test_alarm.py` |
| 9 | Add the project to the portal: id, title, question, its marts folder and its job tag, and each new job in plain words in `jobs.yaml`. Its tables, reports and jobs then appear by themselves. A page of its own, which opens with a finding, is a template and a board of the same name ([ADR-0066](adr/0066-each-project-a-page-with-its-finding.md)). A new operator tool also needs its entry in `tools.yaml`. | `data/portal/projects.yaml`, `jobs.yaml`, `pages/` | `test_every_project_job_and_tool_has_its_link` |
| 10 | Measure a run's memory on real data in a local lake, then in prod's first runs, and record the peak. Update the budget if requests change. | [Memory of a run](#memory-of-a-run), [Platform](platform.md#resource-budget) | `resource budget` (CI) for requests; review for the measurement |
| 11 | Prove a rerun gives the same rows and a backfill resumes, against fixtures, before the merge that reaches prod ([CONTRIBUTING](../CONTRIBUTING.md#local-development)). | the source's tests | review |
| 12 | Document it in the same change: the source's README (contract, limits, how to run), this file's job table and sections, and the runbook's section for operating its jobs. | `data/sources/<source>/README.md`, here, `docs/runbook.md` | `doc links` (CI); review for content |
| 13 | Track it: an issue in the [GitHub Project](https://github.com/users/FilipeFantini/projects/2), and, when the operator wants one, the project's page on `ofantini.com`, in the site's repository. | GitHub, `ofantini.com` | review |

Not yet automatic: a per-project panel in Grafana. It comes with the
pipeline's results in VictoriaMetrics ([#202](https://github.com/FilipeFantini/lagom/issues/202)).
Until then, a project's health is on the portal and in Dagster.

The [repository layout decision](adr/0053-repository-layout-infra-and-data.md)
describes the intended boundary. A new project reuses the deployment backbone.

## Deliberately absent, and when it enters

| Piece | Enters when |
|---|---|
| Postgres serving database with reconciled copies of gold | A resident server first needs to answer readers. Gold in the lake remains the source ([ADR-0041](adr/0041-a-serving-layer-in-postgres-for-the-dashboards.md), decision amended by [ADR-0042](adr/0042-the-dashboards-return-to-dbt-charts.md)) |
| BI for ad-hoc queries, behind a login | A candidate image that passes the security gate and a spike that meets the acceptance criteria ([ADR-0055](adr/0055-superset-spike.md)) |
| A resident Streamlit server | A bespoke interactive page fails the requirements stlite (Streamlit in the browser, served as static files) meets for the Outdoor Endurance Monitor ([ADR-0057](adr/0057-outdoor-endurance-monitor.md)) |
| Signed file URLs with short expiry and recipient audit | A consumer needs time-limited object access |
| Row-level security | A second consumer needs isolated rows |
| PostgREST | A consumer needs a query API |
| A stack based on Iceberg and larger compute engines | A showcase compares where the small stack stops, with its own capacity decision ([ADR-0023](adr/0023-sme-stack-duckdb-on-ducklake.md)) |
| A resident server for the data console, or a catalog product (OpenMetadata, DataHub) on a larger host | One of these appears: the console must write (requests, comments), show content behind a login, answer ad-hoc queries over gold that the browser cannot ([ADR-0056](adr/0056-the-data-console.md), later stages), or offer column-level lineage and search across many sources. More memory alone is not a trigger: a server adds patching, an attack surface and an uptime tied to the host, which the static pages in R2 do not have. It needs its own decision record, and the public console stays static |
| Event ingestion | A source requires it and a separate proposal justifies the budget ([ADR-0052](adr/0052-streaming-leaves-the-platform.md)) |
