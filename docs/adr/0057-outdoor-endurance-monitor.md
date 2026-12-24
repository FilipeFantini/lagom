# ADR-0057 — The Outdoor Endurance Monitor: a second data project on the batch stack

- **Status:** Accepted, by the operator in conversation on 2026-11-28, from
  the proposal and the spike this record writes down. Nothing is built yet;
  the phases below are tracked in the
  [GitHub Project](https://github.com/users/FilipeFantini/projects/2).
- **Date:** 2026-11-28
- **Decided by:** the operator, in conversation on 2026-11-28.
- **Amends:** [ADR-0042](0042-the-dashboards-return-to-dbt-charts.md),
  decision 2 (every page is drawn by `dct render`), for this project's
  interactive pages only (decision 8 below). The earthquakes boards and this
  project's static boards stay on `dct render`.
  [ADR-0056](0056-the-data-console.md), decision 3, and the publication rule
  of [ADR-0044](0044-per-job-credentials-and-the-dashboards-publishing-path.md)
  (a publication lists and deletes only `.html` keys under its prefix), for
  the stlite pages' own prefix (decision 8).
- **Revisits:** the outcome of [ADR-0043](0043-the-dashboards-filter-in-the-browser.md)
  (rejected: no in-page filters), for this project's interactive pages only.
  The rejection stands for the earthquakes boards.

**2026-12-24 amendment.** [ADR-0065](0065-the-endurance-study-computed-whole-every-day.md)
replaces decision 6's frozen fit, gate and drift metric: the study of A, B and C is computed
whole every day. [ADR-0066](0066-each-project-a-page-with-its-finding.md) puts the Atlas and the Lab
into one Endurance page of the portal.

**2026-12-13 amendment: the scope is cut, and the history is twelve months.** Decided by
the operator in conversation on 2026-12-13. Prod's history backfill, started from
2024-02-01, had reached 2024-10 and needed about 40 more days. The
decisions below are left as accepted; these replace them where they differ.

- **What stays.** Models A, B and C, with C as PCA only (decisions 5 and 6); one Lab page
  that compares A, B and C and answers the hypotheses H1 to H5 of the project's
  [issue](https://github.com/FilipeFantini/lagom/issues/172); and the Atlas.
- **What leaves.** The Training Planner, the Data Observatory, forecast reliability, the
  observed sources (decision 9), the other reductions and experiment tracking (decision
  7): phases 4 and 5 of decision 10, whose issues
  ([#176](https://github.com/FilipeFantini/lagom/issues/176),
  [#177](https://github.com/FilipeFantini/lagom/issues/177)) close.
- **stlite leaves** (decision 8's interactive pages, and the four gates it required
  before the first one). The Lab is a `dct render` board: dbt Charts draws bar, line,
  scatter, heatmap and histogram charts, which the comparison needs. So this record no
  longer amends [ADR-0042](0042-the-dashboards-return-to-dbt-charts.md) decision 2 or the
  `.html`-only publication of [ADR-0044](0044-per-job-credentials-and-the-dashboards-publishing-path.md)
  and [ADR-0056](0056-the-data-console.md), and no longer revisits
  [ADR-0043](0043-the-dashboards-filter-in-the-browser.md): every page of the project is a
  board.
- **The history is twelve months, from 2025-12-01**, so it covers every season
  (decision 2 said 2024-02-01). Everything loaded before that day is discarded. Without
  forecast reliability, Previous Runs is needed only for day 0, the model's own value for
  the hour, which feeds `fct_conditions_hourly`: leads 1 to 7 are no longer requested or
  kept, the table's key becomes `(city_id, valid_at)`, and the weekly request weighs 1.7
  (17 variables), not 5.2. The backfill from 2025-12-01 is about 26,900 weighted calls for
  203 cities, about nine days at 3,000 a day, and the steady load about 5,675 a day
  ([source README](../../data/sources/open_meteo/README.md#the-call-budget)). Decision 4's
  "forecast reliability comes from Previous Runs" lapses with it.
- **The restart is a tagged run.** The stored history progress refuses another start, and
  Previous Runs' key and columns change, so the history is restarted once by a run of
  `open_meteo_history` launched with the tag `lagom/open-meteo-restart` = `true`: its first
  load uses dlt's `drop_resources` refresh, which drops every table of the source with its
  state and schema entries, and the same tag makes the run's dbt build a full refresh. One
  tag, not two, so a restart cannot leave gold holding the discarded hours
  ([runbook](../runbook.md#the-open-meteo-jobs)). Considered and rejected: deleting dlt's
  state by hand in the catalog, which needed the owner's credential and left the old table
  shape in place.
- **Freshness of the history sources is measured by load time** (closes
  [#214](https://github.com/FilipeFantini/lagom/issues/214)). Previous Runs and ERA5 are
  checked by dlt's `_dlt_load_id`, the time of their last load, with warn after 9 days and
  error after 16; the newest hour measured how far a backfill had got, and failed every
  hour while one ran. The alarm's text says the timestamp is a load time.

**2026-12-02 amendment.** [ADR-0058](0058-the-endurance-rule-set.md) chooses the
rules' limits and amends decision 5's indices: wind chill replaces UTCI (Open-Meteo has
no longwave radiation, and UTCI models a person walking), WBGT is computed by
`thermofeel` at run time, and the US AQI by the engine. It also adds to decision 4 which
verdicts are kept for good. The decisions below are left as accepted.

**2026-11-28 amendment.** Decision 3's table costs the weekly previous-runs
request at 40 variables (weight 4.0, 114 calls a day). The request asks for the
17 weather variables at day 0 and 5 core variables at leads 1 to 7: 17 + 35 =
52 variables, weight 5.2, about 149 calls a day, and the total becomes about
5,775 a day, 58 % of 10,000. The table in decision 3 is left as accepted;
the [source README](../../data/sources/open_meteo/README.md#the-call-budget)
carries the corrected one. Open-Meteo's pricing page also caps the free tier
at 300,000 calls a month, which this record's requirements omitted: the
steady load is about 173,000 a month, so the backfill from 2024-02-01 (about
126,000 weighted calls for 203 cities) runs under a daily budget over more
than a month, beside the live runs.

## Context and problem

Lagom runs one data project, USGS earthquakes. The operator wants a second
one that exercises analytical work the first does not: an unsupervised study
of how far dimensionality reduction preserves the information needed for a
decision.

The project recommends hours for outdoor endurance training (running and
cycling) in about 200 cities, from hourly weather and air-quality forecasts,
and states how long each favourable window lasts. Its research question:
*can dimensionality reduction preserve the environmental information needed
for outdoor endurance recommendations, while revealing the limits of
conventional weather-based decisions?* Three models are compared:

- **A, conventional:** temperature, precipitation and wind only. The baseline.
- **B, full:** every relevant variable, with rules taken from the literature
  and recognised organisations. The operational reference, not a
  physiological truth.
- **C, reduced:** the variables projected with PCA, reconstructed by its
  inverse transform, and judged by B's rules.

A × B measures what the extra variables add; B × C what the reduction loses;
A × C both. A negative result is a valid finding. No supervised learning in
this phase. The pages recommend; they do not guarantee safety or prescribe
training.

## Requirements and constraints

- The existing stack and its limits: dlt into DuckLake on R2, dbt, Dagster
  with one run at a time per environment and 1 GiB per run, static pages, no
  new resident process ([platform principles](../platform.md#principles)).
- Open-Meteo's free, non-commercial tier: fewer than 600 calls a minute,
  5,000 an hour and 10,000 a day. A call with more than 10 variables, or more
  than two weeks of data for one location, counts as several. The limit is per
  IP address, so **staging and prod share one quota**, from the node. Data is
  CC BY 4.0; air quality also credits CAMS.
- R2's free 10 GB is for the whole account. On 2026-11-28 it held 4.8 GB:
  prod backups 1.84 GB, prod lake 0.96 GB, staging lake 1.14 GB, the dashboards
  0.01 GB, and 0.85 GB of staging backups that
  [ADR-0046](0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md)
  left to be deleted by hand.
- The operator prefers coverage and history over refresh frequency.
- Every recommendation is reproducible: the input values, the fitted model
  and the rule set it came from are recorded with it. DuckLake snapshots
  older than seven days are expired by `lake_maintenance`
  ([data.md](../data.md#orchestration--dagster-jobs)), so a snapshot id cannot
  be the only record of the data a fit or a recommendation used.
- Methodological agreement, meteorological accuracy and physiological
  validity are reported apart. Agreement with model B is never presented as
  proof of safety or performance.

## The spike (2026-11-28)

Local only, in arm64 containers on the operator's Mac; 23 calls to
Open-Meteo for Delhi, La Paz, Singapore and Madrid; nothing in the repository
or the cluster. Scripts and raw output are kept outside the repository.

**Variables.** The Forecast and Previous Runs APIs return all 17 weather
variables requested, UV index included. The Historical Weather API (ERA5)
returns 16 of them; its UV index is always null. Air quality returns PM2.5,
PM10, CO, NO2, SO2, O3, dust, UV, US and European AQI everywhere, with values
that change every hour, from 2022-08-04 outside Europe and 2013 in Europe.
Pollen is null outside Europe, and zero in Madrid out of season. Previous Runs
holds the forecasts issued one to seven days before, complete from
2024-01-19 (a gap from 2023-12-30); their error grows with lead time (Delhi
temperature, October 2025: 0.77 °C at one day, 1.48 °C at seven).
`timezone=GMT` returns UTC. Each API snaps a city to its own grid cell.

**Storage**, as Parquet with zstd, float32:

| Data | Measured | Extrapolated |
|---|---|---|
| ERA5, air quality and previous runs, 3 years | 0.69–0.89 MB per city-year | 0.42–0.53 GB for 200 cities |
| Every 2-hourly forecast, full 7-day horizon, 200 cities | 20–50 B a row | 3.0–7.3 GB a year; 0.25–0.6 GB for 30 days |

The lower figure is one file per year; the higher, one per month. Files
written by many small runs fall between them.

**Memory**, `python:3.13-slim` with `--memory=1g`, 200 cities × 3 years ×
22 variables (5.3 M rows, 462 MiB as float32):

| Method | Peak |
|---|---|
| Imports alone | 175 MiB |
| `StandardScaler` + `PCA` on the whole matrix | killed at 1 GiB |
| Whole matrix, scaled in place in chunks | 678 MiB |
| PCA fitted on a 20 % sample per city | 514 MiB |
| `IncrementalPCA`, one city per batch | 272 MiB |
| Transform and reconstruct for k = 2, 3, 5, 8, 12, city by city | 513 MiB, 52 s |

Reconstructions of synthetic data take about 640 MB per k as Parquet.

**Image growth** (installed size, arm64, all from wheels): scikit-learn
216 MiB; pythermalcomfort 367 MiB, because it pulls numba and llvmlite;
umap-learn 413 MiB, for the same reason; mlflow-skinny 72 MiB; full mlflow
660 MiB.

**stlite** (Streamlit run in the browser by Pyodide), `@stlite/browser`
1.12.3, Pyodide 314.0.3: a page with a city selector and a chart over 30,000
rows works with every file served from its own origin, with no request to
another origin, tested with the network off. It needs `pyodideUrl` pointed at
the self-hosted `pyodide.mjs` and two wheels Streamlit needs and Pyodide lacks
(`itsdangerous`, `python-multipart`), served beside the page; without them it
fetches from jsDelivr and PyPI at run time. 97 files, 30 MiB gzipped, 10.3 s
to the first interactive render on a fast machine with no network delay;
0.6 s per interaction after that. The repository's browser check
(`data/dashboards/ci/page_requests.py`) passes a page that does fetch from
PyPI, because it stops observing before Python finishes loading.

## Alternatives considered

**ERA5 as the history.** Independent of the forecasts, but without UV and
with a delay of about five days. Previous Runs gives every variable, the
issued forecasts by lead time, and the same source as live recommendations.
ERA5 stays as an independent reference, not the input.

**Keep every forecast as it was fetched.** The literal reading of "preserve
forecasts as known at the time", at 3–7 GB a year in prod alone. Previous Runs
already keeps, at the source, what was forecast one to seven days ahead, so
only the recent forecasts and the recommendations need to be ours.

**Hourly refresh.** Planning to 70 % of the quota (decision 3's arithmetic),
hourly fits about 130 cities and two-hourly about 245; the operator prefers
coverage, so two-hourly with about 200.

**PCA on the whole matrix.** Fits only when scaled in place by our own code,
at two thirds of the limit before Dagster and dbt are counted. `IncrementalPCA`
takes 272 MiB, and its components can be compared with a full fit in CI on a
small fixture.

**PCA as a dbt Python model.** Keeps it in dbt's lineage, but contracts on
Python models are limited and the fitted state (components, means, scales)
is not a table dbt manages. A Dagster asset fits and writes the fitted state
as tables; dbt reads them as sources, so lineage still runs through dbt.

**Rules in SQL for A and B, in Python for C.** Two implementations of the same
rules drift, and the comparison would measure the drift. One implementation
judges all three.

**pythermalcomfort in the image.** 367 MiB for two indices. UTCI and WBGT are
published formulas; written in numpy, they are checked in tests against
pythermalcomfort, installed in the test environment only.

**A resident Streamlit in the cluster.** A first public dynamic endpoint: a new
access channel, memory on the node, and an attack surface. stlite gives the
same interaction from a static page. It stays the fallback if stlite fails its
requirements.

**A static page filtering with Vega-Lite** ([ADR-0043](0043-the-dashboards-filter-in-the-browser.md),
rejected for the earthquakes boards, whose tooltips were enough). About
300 KB rather than 30 MiB, but the page code and its gate are ours to write,
and the planner and the labs need Python (PCA and the rules) in the page.
These pages are interactive by purpose, which is why decision 8 revisits that
outcome for this project.

## Decision

1. **A second data project on the shared stack.** Sources under
   `data/sources/`, models in the warehouse, assets in the shared code
   location, the existing run slot ([data.md, Add a project](../data.md#add-a-project)).
   No new namespace and no new resident process.
2. **Open-Meteo first.** Forecast and Air Quality for the live data; Previous
   Runs for history and for forecast reliability by lead time; ERA5 as an
   independent reference. History from 2024-02-01. The cities are a seed,
   chosen for variety of climate (Köppen), altitude, hemisphere and air
   quality; a city lacking a variable (pollen outside Europe) keeps it null,
   and the pages say so.
3. **Cadence inside the quota, planned to 70 % of it.** Prod: about 200
   cities, weather every two hours, air quality twice a day (CAMS updates
   every 12 hours), previous runs and ERA5 once a week, seven days per request.
   Staging: three to five contrasting cities, so prod keeps the quota. The
   arithmetic, by Open-Meteo's weighting (variables ÷ 10, at least 1, for up
   to two weeks of one location):

   | Request, per city | Variables | Weight | Calls a day, 200 cities |
   |---|---|---|---|
   | Weather forecast, 12 a day | 17 | 2.0 (rounded up) | 4,800 |
   | Air quality, 2 a day | 16 | 1.6 | 640 |
   | Previous runs, weekly: 5 core variables × day 0 to 7 | 40 | 4.0 | 114 |
   | ERA5, weekly | 16 | 1.6 | 46 |
   | Staging, 5 cities, the same cadence | | | about 140 |
   | **Total** | | | **about 5,740, 57 % of 10,000** |

   A city costs about 28 calls a day, so 70 % of the quota holds about 245.
   The backfill is spread over days below the daily limit, and the first runs
   measure the real weights, which the pages Open-Meteo publishes give only by
   example.
4. **Retention by purpose.** The forecasts as fetched stay 30 days in prod and
   7 in staging, then are deleted by maintenance. The recommendations, with
   the forecast values each was made from, are kept. Forecast reliability
   comes from Previous Runs. Reconstructions are never stored: they are
   computed city by city in memory, and only the rules' verdicts and the
   reconstruction errors are written.
5. **One rule engine for A, B and C.** One Python implementation applies one
   rule set to three inputs: the conventional variables, all variables, and
   the reconstructed variables. Derived indices (UTCI, WBGT, AQI, wind chill,
   VPD) are computed inside the engine from whichever input it judges, so PCA
   sees only raw variables and no phenomenon is counted twice. The rules are a
   versioned seed: variable, limit, sport, severity and citation per rule.
   Critical limits are rules of B and are never dropped for carrying little
   variance.
6. **PCA fitted incrementally, frozen, and promoted by a gate.** A Dagster
   asset fits `IncrementalPCA` one city at a time on a training window and
   writes the fit as tables: `fit_id`, the window's bounds, variables,
   scaling, components, explained variance, the image's commit, and
   `rule_version`. The window's bounds over the history tables, which keep
   every hour, are what reproduces a fit; the DuckLake snapshot id is recorded
   too, but is readable only until maintenance expires it after seven days. A refit is a *candidate* and becomes *active* only if it
   meets agreement and reconstruction-error limits on a later holdout window.
   New observations are projected into the active fit; drift is a gold metric
   that can raise a candidate. Every recommendation names the `fit_id` and
   `rule_version` it came from. CI checks that with every component kept, C
   agrees with B everywhere, and that A equals B on the conventional
   variables.
7. **Experiment tracking with no server**, when other methods are compared
   (phase 5): MLflow with its backend in the environment's Postgres and its
   artifacts in the lake's bucket, its UI run on the operator's machine on
   demand. `mlflow-skinny` in the image, not the full package. Its setup gets
   its own short spike.
8. **Interactive pages in stlite, static pages in dbt Charts.** The Training
   Planner and the Recommendation and Dimensionality Labs are stlite pages,
   every file self-hosted in the dashboards bucket, `.wasm` and `.mjs` served
   with their types, reading Parquet files the pipeline exports from gold. The
   Global Endurance Atlas and the Data Observatory are `dct render` boards. The
   operator accepts a first visit of about 30 MiB and 10–30 s; the page says
   it is loading. Lineage is kept by declaring each stlite page as a dbt
   exposure of type `application` on the gold models it reads, and by making
   the export a Dagster asset downstream of gold. Before the first stlite page
   is published, four things must exist, none of which does today:
   - **the metadata contract extended** to require an exposure for every
     stlite page, with its url and owner, depending on exactly the models the
     page's export reads (today it walks only the `dct` boards);
   - **CI's browser check** observing the page until Python has loaded, and
     failing on any request to another origin;
   - **a check comparing the exported files with gold,** as `check_boards.py`
     does for the boards;
   - **a publishing path for many files:** one prefix per page in the
     dashboards bucket, every file uploaded with its content type, and stale
     files of any extension deleted under that prefix only, which amends the
     `.html`-only rule of ADR-0044 and ADR-0056 for these prefixes.
9. **Observed data where it adds evidence** (phase 4). ERA5 and CAMS are
   models, so "observed versus modelled" needs observations: OpenAQ (stations,
   a free key the operator seals) and NOAA's Integrated Surface Database
   (hourly station weather, no key), matched to the cities by nearest station.
   NASA FIRMS (fires) is optional; NASA POWER adds nothing Open-Meteo lacks.
10. **Phases**, each a pull request series with its documentation:
    1. ingestion: the city seed, Open-Meteo sources, bronze to gold with
       tests, reconciliation and freshness, staging validated;
    2. the rule engine, models A and B, windows and their duration, the Atlas;
    3. model C, agreement and the False Favourable Rate, the two Labs;
    4. forecast reliability, observed sources, the Observatory, the Planner;
    5. other reductions (Kernel and Sparse PCA; UMAP and t-SNE for exploration
       only, since they do not reconstruct), with experiment tracking.

## Consequences

**Positive.** A second project on the stack with no resident memory. The
comparison is fair by construction: one rule engine, one rule set, versions
recorded. A fit cannot replace the active one without passing a gate. The
interactive pages add no server and no access channel.

**Negative, and what it costs.**

- **The image grows** by about 216 MiB for scikit-learn, and 72 MiB later for
  mlflow-skinny. First pulls take longer; later runs reuse the node's copy.
- **The run slot gets busier:** a run every two hours in prod beside `usgs`
  twice a day and maintenance daily. Each run's duration is measured in phase
  1.
- **stlite pages are heavy on a first visit,** and a second engine renders
  pages beside `dct`. Its pinned versions are ours to upgrade.
- **Four gates and paths to build before the first stlite page** (decision 8):
  the contract extension, the browser check, the export check and the
  many-file publication. CI runs the browser check from `.github/workflows/`,
  a guarded path, so that change needs the operator's approval.
- **Forecasts older than 30 days are not ours to replay;** Previous Runs is
  the record of forecasts by lead time, at daily rather than two-hourly
  issuance.

## Risks, cost, and reversal

- **Open-Meteo's terms.** A non-commercial portfolio fits the published
  examples, but is not named; a change of terms or of the quota stops
  ingestion, loudly. The pages credit Open-Meteo and CAMS.
- **R2.** About 1.5 GB more in prod; the account would hold about 6.3 GB, or
  5.5 GB once the old staging backups are deleted. Measured in phase 1.
- **Memory.** 272 MiB for the fit was measured on synthetic data with no
  missing values; imputation can add copies. Each phase measures its run's
  peak in staging, as [data.md](../data.md#memory-of-a-run) records for the
  others.
- **Cost:** none in money while inside the free tiers.
- **Reversal:** each phase is removable on its own. Removing the project
  deletes its assets, models, seeds and pages, and its tables are dropped from
  the lake; USGS is untouched.

**Reconsider when** the quota or R2 stops fitting the city count, a page
needs data a visitor must not download in full, or the operator wants
supervised learning (a new record).

Sources checked on 2026-11-28: open-meteo.com's pricing, terms, Air Quality and
Previous Runs pages; the spike's logs, kept outside the repository.
