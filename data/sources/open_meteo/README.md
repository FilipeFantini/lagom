# open_meteo — weather and air quality

Extraction and load of hourly weather and air quality for about 200 cities into
the `bronze` schema. The source of the Outdoor Endurance Monitor
([ADR-0057](../../../docs/adr/0057-outdoor-endurance-monitor.md)), phase 1. This
directory holds the ingestion code, the city list and the Dagster assets
([`assets/`](assets/__init__.py)); the dbt models are in
[`data/warehouse`](../../warehouse/README.md#the-open-meteo-models) and the two
jobs and their schedules in [`data/orchestration`](../../orchestration/README.md).

| | |
|---|---|
| **Source** | Four free Open-Meteo APIs, no key: Forecast (`api.open-meteo.com`), Air Quality (`air-quality-api.open-meteo.com`), Previous Runs (`previous-runs-api.open-meteo.com`) and Historical Weather, which serves ERA5 (`archive-api.open-meteo.com`). The cities' coordinates come from Open-Meteo's Geocoding API once, and are committed. |
| **Destination** | dlt `ducklake` destination in prod, or a local lake for development, dataset `bronze`, tables `open_meteo_*`. The command line takes the destination as a required argument, as USGS's does |
| **Freshness** | Checked by dbt per table ([warehouse tests](../../warehouse/README.md#tests)): forecast 3 h / 6 h, air quality 14 h / 26 h; previous runs and ERA5 by the time of their last load, 9 / 16 days |
| **Volume** | one forecast run is about 34,000 rows (203 cities × 168 hours); the history is twelve months from 2025-12-01, about 1.8 million rows a year in each history table |

## The resources

One dlt source, `open_meteo`, with two resources: `cities`, and `open_meteo`,
which writes to four tables. Everything about the source lives in
[`ingestion/source.yaml`](ingestion/source.yaml): URLs, variables, windows, the
quota pacing and the retry. The Python contains none of them.

| Table | API | Variables | Key | Write disposition |
|---|---|---|---|---|
| `open_meteo_cities` | the city list | 12 columns of [`cities.csv`](cities.csv) | `city_id` | `replace` |
| `open_meteo_forecast` | Forecast, 7 days, hourly | 17 weather variables | `(city_id, valid_at, issued_at)` | `merge` |
| `open_meteo_air_quality` | Air Quality, 5 days, hourly | 16: PM10, PM2.5, CO, NO₂, SO₂, ozone, dust, UV, US and European AQI, six pollens | `(city_id, valid_at)` | `merge`, latest wins |
| `open_meteo_previous_runs` | Previous Runs, by window | the 17 weather variables, the model's own value for the hour (day 0) | `(city_id, valid_at)` | `merge` |
| `open_meteo_era5` | Historical Weather (ERA5), by window | 16 weather variables: no UV index | `(city_id, valid_at)` | `merge` |

The 17 weather variables are `temperature_2m`, `relative_humidity_2m`,
`dew_point_2m`, `surface_pressure`, `precipitation`, `cloud_cover`,
`wind_speed_10m`, `wind_direction_10m`, `wind_gusts_10m`, `shortwave_radiation`,
`direct_radiation`, `diffuse_radiation`, `uv_index`, `is_day`,
`wet_bulb_temperature_2m`, `vapour_pressure_deficit` and `sunshine_duration`.

**Time is UTC.** Every request sends `timezone=GMT`, and a response whose
`utc_offset_seconds` is not 0 is rejected, so `valid_at` is always an instant in
UTC, stored as `TIMESTAMP WITH TIME ZONE`. Every measure is `DOUBLE`, `is_day`
(0 or 1) and the AQIs included, so a value that arrives as `1` today and `1.5`
tomorrow cannot change a column's type.

**Forecasts are kept as issued.** `forecast` has `issued_at`, the run's time
floored to the hour in UTC, in its key: each hourly run adds the rows of a new
issue, and a rerun in the same hour merges onto the same rows. `lake_maintenance`
deletes the rows older than the retention, 30 days in prod and 7 in a local `dev` run
([how the environment is known](#which-cities-an-environment-loads)). `air_quality` has no issue
in its key: the newest forecast replaces the older one for the same hour, and
`fetched_at` says when.

**`previous_runs` is the history.** One row per city and hour: day 0 of Previous
Runs, the model's own value for that hour, with all 17 variables. The API also
serves what the forecasts issued 1 to 7 days earlier said; the project stopped
asking for them when forecast reliability left its scope
([ADR-0057](../../../docs/adr/0057-outdoor-endurance-monitor.md), amendment of
2026-12-13). Open-Meteo keeps these runs complete from 2024-01-19.

**Schema contract.** Each table declares every column and its type, and
`schema_contract` freezes data types and columns: a new column or a changed type
fails the run instead of evolving the table. The rows are built from the
declared names, so what protects against a surprise in the API is the response
check below. The city table is the one exception, because the code, not the API,
defines it: when its declared columns (`CITY_COLUMN_TYPES`) differ from those dlt
recorded in the lake, a run first rebuilds that table alone with dlt's
`drop_resources` refresh, logs `the city table's columns changed (...)`, and then
loads as usual. The other tables and the history progress are untouched
([ADR-0058](../../../docs/adr/0058-the-endurance-rule-set.md), decision 4).

## The call budget

Open-Meteo's free tier allows fewer than 600 weighted calls a minute, 5,000 an
hour and 10,000 a day ([terms](https://open-meteo.com/en/terms)). The pricing
page also lists 300,000 a month, which ADR-0057 does not mention. The limit is
per IP address: prod's runs share the node's, and a local run spends the developer's own.

A request counts as `max(1, variables / 10) × max(1, days / 14)` calls
(`weighted_calls` in `pipeline.py`). That formula is inferred, not published: the
pricing page gives only examples, 2 weeks of 15 variables as 1.5 calls and 4
weeks as 3.0. The formula reproduces both, which requires the 4-week example to
have 15 variables as well; the page does not say. The first runs compare it with
the quota's real fall, as the ADR plans.

| Request, per city | Variables | Weight | Calls a day, 200 cities |
|---|---|---|---|
| Weather forecast, 12 a day | 17 | 1.7 by the formula, planned at 2.0 | 4,800 planned |
| Air quality, 2 a day | 16 | 1.6 | 640 |
| Previous runs, weekly, 7 days | 17 | 1.7 | 49 |
| ERA5, weekly, 7 days | 16 | 1.6 | 46 |
| **Total** | | | **about 5,535, 55 % of 10,000** |

The weekly previous-runs request asked for 52 variables (weight 5.2, 149 a day)
while it also fetched leads 1 to 7; since the amendment of 2026-12-13 it asks for
the 17 weather variables only. By the formula the forecast weighs 1.7, which would
bring the total to about 4,815. The staging environment's 5 cities added about 140 a
day until it was retired ([ADR-0060](../../../docs/adr/0060-one-environment-merge-to-prod.md)).

**The monthly limit.** At 5,535 a day, a month is about 166,000 calls, 55 % of
300,000. The backfill is not free: from 2025-12-01 to 2026-12-12, 377 days, it is
27 requests of at most 14 days for each city and resource (the last one shorter,
weighing the same), and 4.9 calls per city per chunk (1.7 + 1.6 + 1.6), so
**about 26,900 weighted calls for 203 cities** (27 × 4.9 × 203; 9,300 of them
previous runs, 8,800 each air quality and ERA5): **about nine days** at the history
job's 3,000 a day. That is the figure for a restart on 2026-12-13; each fortnight later
adds a chunk, about 1,000 calls. The backfill of the 5 `dev` cities is about 660.

**Pacing.** `Pacer` spaces the requests so that their weight stays at or below
300 a minute, half the limit: a request of weight w books `w × 0.2` s before the
next one. A full forecast run of 200 cities (340 calls) takes about 70 s. The
clock and the sleep are injected, so no test waits.

**The total of each run is logged**, `open_meteo live run: 4 requests, 6.6
weighted calls`, and printed by the command line. Retries are not counted: a
request counts once, by its weight.

## Failing loudly

- **Retry, and what happens when it is spent.** The HTTP calls go through dlt's
  `dlt.sources.helpers.requests.Client` (dlt 1.31.0, which uses `tenacity`; the
  `rest_api` source USGS uses is the same client). It retries a response with
  status **429 or any 5xx**, and a **connection error, a timeout or a truncated
  body**, for `max_attempts` attempts **in all**, waiting `backoff × 2^(n−1)`
  seconds before retry n, never more than `max_retry_delay`; a `Retry-After`
  header (seconds or a date) replaces the computed wait, within the same cap. Any
  other status (400, 403, 404) is not retried. When the attempts are spent the
  last response is raised as an HTTP error. This pipeline sets 4 attempts, a
  backoff of 10 s and a cap of 60 s: waits of 10, 20 and 40 s, 70 s in all, enough
  to outlast a spent per-minute limit and short of a spent day. The error is then
  `OpenMeteoError`, which names the endpoint and the city and carries the API's
  own `reason`, which says which limit is spent:
  `forecast (https://api.open-meteo.com/v1/forecast) for city 'delhi': HTTP 429
  after 4 attempts: Daily API request limit exceeded. Please try again
  tomorrow.` Nothing catches it: the run fails. dlt's defaults (5 attempts, 1 s,
  300 s) would sit for minutes on a spent day.
- **A response is checked before a row is built.** It is rejected, naming the
  endpoint and the city, when: the body is an error; `utc_offset_seconds` is not
  0; the hourly variables are not exactly those requested; an array differs in
  length from `time`; the hours are not consecutive, not the number asked for, or
  do not start where the request did; a value is not a number or null; the
  variable named `required_variable` in the YAML (temperature or PM2.5) is null
  for the whole window; or a live forecast does not start today in UTC. There is
  no coercion and no default.
- **Nulls stay nulls.** Pollen is null outside Europe, a forecast hour can be
  null; they load as null and the models decide.
- **A history that cannot be continued fails.** See below.
- **A failure never half-loads a batch,** and keeps the batches before it.

## History: the backfill and the weekly runs

`previous_runs`, `air_quality` and `era5` have a past. One mechanism loads it,
for the backfill from `history.since` (2025-12-01: twelve months, so every season)
and for the weekly runs alike. Only the budget differs.

**What a run asks for.** For each (resource, city) dlt's state holds `through`,
the first day not loaded yet, and the day the history started, `since`. A run
asks for the days from `through` up to the last day the API has settled:
yesterday, or for ERA5 5 days behind today (its documented delay; a request for
that day returned complete data on 2026-11-28). Requests span at most 14 days
(`chunk_days`); a longer one weighs more. They are made in time order: a chunk
for every resource and city before the next chunk, so the lake holds the same
days of every resource whenever a run stops.

**The budget.** `--max-weighted-calls` is the most this invocation may spend. The
run stops before the first request that would pass it, prints what remains and
exits normally; the next invocation continues from the state. Work is committed in
batches of `batch_weighted_calls` (500), each its own pipeline run, so a failure
(a spent quota, an outage) keeps everything before the failing batch, and the
rerun starts there.

**A week at a time.** A request costs the same for one day as for fourteen, so a
daily history run that fetched each new day would pay about seven times the weekly
plan. `history.min_days` (7) is the fewest days a (resource, city) must have pending
for the run to ask for them; a pair with fewer waits for a later run, and the run
reports how many wait (`waiting: 609 (resource, city) pairs with too few days
pending`). A backfill owes years, so it is not held back: the rule is decided once,
when the plan first reaches a pair, and the last few days of a backfill are loaded
with the rest. A window that fits in one request (`chunk_days` or less) is sent as
one, not cut at the next chunk boundary, which would otherwise make two requests of a
week that straddles it. `--min-days 1` loads whatever is pending, for an operator who
wants a day now.

**Idempotent.** Loading a day twice merges onto the same key. A finished window
makes no request at all: the second invocation reports 0 requests and loads
nothing new.

**State.** dlt keeps it in its pipeline state, which it saves to the destination
with each load (`_dlt_pipeline_state`), so a Dagster run Pod, which starts with no
disk, restores it from DuckLake, and it can be read with SQL. A different
`--since` from the one a history started with fails with `HistoryStateError`:
moving the start would leave a gap or load a day twice.

**Restart.** Starting again from another day is a decision, made with a run of the
`open_meteo_history` job tagged `lagom/open-meteo-restart` = `true`
([runbook](../../../docs/runbook.md#the-open-meteo-jobs)); the refusal names the tag.
`run_history(restart=True)` runs its first batch with dlt's `drop_resources` refresh:
before it extracts, dlt wipes the state of both resources, and the load drops every
table they write (forecast, air quality, previous runs, ERA5, cities) with dlt's
schema entries for them, and creates them again from the code's columns. The history
then loads from `history.since`, and the next runs resume as usual. A restart that
fails before its first batch is loaded leaves the lake as it was. The same tag makes
the run's `dbt build` a full refresh, so `fct_conditions_hourly` loses the hours bronze
no longer holds. The forecast comes back with the next live run; that run asks for air
quality only at 10:20 and 22:20, since the history's air-quality backfill has already
filled the table, so until then the newest air quality (today and the days ahead) is
missing. Tested against a DuckLake on disk with a SQLite catalog
(`data/orchestration/tests/test_open_meteo_restart.py`); prod's catalog is Postgres.

**Replay limits.** Open-Meteo holds these forecasts and analyses, and is the
only record of them; this pipeline cannot replay a forecast it did not fetch.

| Data | From |
|---|---|
| Previous Runs | 2024-01-19 (a gap from 2023-12-30) |
| Air quality | 2022-08-04 outside Europe, 2013 in Europe |
| ERA5 | 1940, with a 5-day delay |

ERA5's newest days are preliminary (ERA5T) and may be revised when the final
reanalysis replaces them. The pipeline loads a day once, 5 days after it, and does
not fetch it again.

## Running it

By hand, everything runs from the repository root, because dlt reads `.dlt/` from
the working directory. In prod Dagster runs it, with the
destination from dlt's environment variables
([USGS README](../usgs/README.md#running-it) explains both).

```sh
uv run --project data/sources/open_meteo python data/sources/open_meteo/ingestion/pipeline.py --help
```

`--destination` and `--cities` have no default, so a run never writes somewhere,
or for a number of cities, nobody chose. `--cities dev` selects the five cities
of the `dev` subset (flagged `in_dev`, below); `all` the whole list.

### Which cities an environment loads

Dagster does not pass a flag: the assets read `LAGOM_ENVIRONMENT`, which prod's
Helm values set on the code server (and so on every run). `prod` loads `all` and
keeps the forecasts 30 days; `dev`, for a local run of the code location, loads
`--cities dev` and keeps them 7. A missing or unknown value fails the asset, and the maintenance step,
naming the variable; the code location still loads, so `usgs` is unaffected. The
mapping is
[`lagom_orchestration/environment.py`](../../orchestration/lagom_orchestration/environment.py).

dlt sends anonymous usage telemetry unless `RUNTIME__DLTHUB_TELEMETRY=false` is
set. The tests set it; set it wherever the pipeline runs.

**The newest forecasts**, for the five `dev` cities, into a local DuckDB file
named `open_meteo.duckdb` in the current directory (git-ignored):

```sh
uv run --project data/sources/open_meteo python data/sources/open_meteo/ingestion/pipeline.py \
  live --destination duckdb --cities dev
```

**History**, 500 weighted calls at most; run it again to continue. With the five
`dev` cities, all of it is about 660 calls:

```sh
uv run --project data/sources/open_meteo python data/sources/open_meteo/ingestion/pipeline.py \
  history --destination duckdb --cities dev --max-weighted-calls 500
```

It prints the rows handed to dlt for each table, the weighted calls spent, and
`remaining: N requests, W weighted calls; run again to continue`. `--resources`
picks some of the resources, `--until` stops earlier than the API has settled,
`--min-days` overrides `history.min_days`, and `--since` is the first day of the
history (default `history.since`, 2025-12-01).

**Try DuckLake locally**, so that dbt's `dev` target builds on what it loaded:
[CONTRIBUTING, Local development](../../../CONTRIBUTING.md#local-development).

## In Dagster

Two assets in [`assets/__init__.py`](assets/__init__.py), one per job
([orchestration](../../orchestration/README.md), the
[runbook](../../../docs/runbook.md#the-open-meteo-jobs)):

| Job | When (UTC) | Asset | What |
|---|---|---|---|
| `open_meteo_live` | `20 */2 * * *` | `open_meteo_live_bronze` | `live` for the environment's cities: the forecast every run, and air quality at 10:20 and 22:20 only (`AIR_QUALITY_HOURS_UTC`), and in any run while the air-quality table has no row (an environment's first run, so the models after it find the table; the asset looks in the lake, read-only). CAMS updates every 12 hours, so asking more often buys the same values at 1.6 calls a city; these two hours are an assumption to check in a run's log (the values change between the two fetches) |
| `open_meteo_history` | `40 3 * * *` | `open_meteo_history_bronze` | `history` with `--max-weighted-calls 3000`: previous runs, air quality, ERA5 last |

**The budget.** The history run spends at most 3,000 weighted calls: with the live runs
(about 5,535 a day in prod) a day stays under 10,000 and a month under 300,000, and the
backfill from 2025-12-01, about 26,900 calls, takes about nine days. A second history run
on the same day, launched by hand, would pass the daily limit. In steady state a week of
history is about 1,000 calls (203 cities × 4.9), and `min_days` makes the daily run ask
only when a week has built up, so the budget is a ceiling there. A full budget is now
about 1,830 requests, against about 1,070 while Previous Runs carried the leads, so a run
takes longer at the same budget ([runbook](../../../docs/runbook.md#the-open-meteo-jobs),
*Check after a deploy*).

**Restart.** A run of `open_meteo_history` tagged `lagom/open-meteo-restart` = `true` drops
the source's tables and the history's progress, loads from `history.since`, and builds the
history models whole ([above](#history-the-backfill-and-the-weekly-runs)). No job or
schedule sets the tag.

**The environment** picks the cities and the retention, from `LAGOM_ENVIRONMENT`
([above](#which-cities-an-environment-loads)): prod loads `all` and keeps forecasts 30 days,
a local `dev` run `--cities dev` and 7. `lake_maintenance` deletes the older issues of
`open_meteo_forecast`, by `issued_at`, before it compacts.

**What the models build.** The live job builds the cities' and the forecast's models, the
history job the history's; Dagster skips the history job's models when the run made no
request. Silver is a set of views, so only gold is rewritten
([warehouse](../../warehouse/README.md#the-open-meteo-models)).

## The city list

[`cities.csv`](cities.csv) has 203 rows, the seed of the project. Columns:
`city_id` (a stable lowercase slug), `name`, `country_code`, `continent`,
`latitude`, `longitude`, `elevation_m`, `timezone`, `population`, `koppen_class`,
`in_dev` (the `dev` subset, below) and `selection_note` (why the city is in the list). `koppen_class` is the one
climate column, and it is a lookup, not something the data was asked: the project uses it
for one thing, the ACSM heat region of each city's heat limits
([ADR-0058](../../../docs/adr/0058-the-endurance-rule-set.md)). The climate regimes the
analysis finds are still the data's.

**The criterion** is variety, for a broad analysis: 6 continents (58 cities in
Asia, 39 in Europe, 34 in Africa, 32 in North America, 26 in South America, 14 in
Oceania; Antarctica has no city), 114 countries; 50 cities in the southern
hemisphere, latitudes from 54.8° S to 78.2° N, 26 within 10° of the equator and 10
beyond 60° N; 49 at sea level (under 20 m) and 17 above 2,000 m, up to La Paz at
3,782 m; coastal and continental, humid and arid; and air quality from the
heavily polluted (Delhi, Lahore, Dhaka, Kathmandu, Ulaanbaatar, Mexico City,
Tehran) to the very clean (Reykjavik, Hobart, Perth, Auckland, Honolulu).
Istanbul, Baku, Tbilisi and Nicosia are left out because their continent is a
matter of convention; Honolulu is assigned to Oceania.

**How it was built.** The names were chosen first, by hand, for those criteria.
Each was then resolved with Open-Meteo's
[Geocoding API](https://open-meteo.com/en/docs/geocoding-api), one request per
city, at least a second apart, filtered by country so that a homonym is not
taken, taking the populated place with the largest population among the results
named like the query. 205 requests in all. The coordinates, elevation, time zone
and population are the geocoder's, which are
[GeoNames](https://www.geonames.org/)' (CC BY 4.0). Four cities needed a decision:

- Sankt Moritz resolves to a hamlet with an elevation of 2,270 m; St. Moritz,
  the town, is 1,845 m and is the one in the list.
- Tromsø, Punta Arenas and Suva have no GeoNames elevation (-9999); their 14, 12
  and 7 m come from Open-Meteo's Elevation API.
- Marrakech and Tamanrasset were not found under those spellings and were
  resolved as Marrakesh and Tamanghasset.

The script and the raw responses are not in the repository; the CSV is the
artefact, and a test checks that it stays varied.

**The Köppen class** of each city is its class in the 1991-2020 map of Beck, H.E., McMullen,
L.E., Vergopolo, N.R. *et al.*, [*High-resolution (1 km) Köppen-Geiger maps for 1901-2099
based on constrained CMIP6 projections*](https://doi.org/10.1038/s41597-023-02549-6),
Scientific Data 10, 724 (2023), data set on
[figshare](https://doi.org/10.6084/m9.figshare.21789074.v2), CC BY 4.0: the file
`1991_2020/koppen_geiger_0p00833333.tif`, read at the pixel of the city's coordinates.
Three cities whose pixel was water, Tromsø, Anchorage and Ushuaia, took the nearest land
pixel, one pixel (about 1 km) away. The classes are the 30 of the map's legend, and
`load_cities` rejects any other. The lookup script is not in the repository, as with the
geocoding; the column is the artefact.

**The `dev` subset** is five strongly contrasting cities: Delhi (polluted
subtropical megacity), La Paz (3,782 m, southern hemisphere), Singapore
(equatorial, humid), Madrid (Mediterranean plateau, pollen) and Fairbanks
(subarctic, continental, the coldest). A local run loads only these, so it is
small and cheap. The column `in_dev` flags them. It was `in_staging` until the
staging environment was retired
([ADR-0060](../../../docs/adr/0060-one-environment-merge-to-prod.md)): the columns of
`bronze.open_meteo_cities` are frozen (`schema_contract`), so the rename reached prod
through the history restart, which drops that table and dlt's schema
([runbook](../../../docs/runbook.md), *Restart the history*). A live run on the new
image before the restart fails on the frozen column, loudly, and the restart clears it.

## Tests

```sh
uv run --project data/sources/open_meteo pytest data/sources/open_meteo
```

The tests load recorded JSON through the real dlt pipeline into a DuckDB file in
a temporary directory, with HTTP answered by `requests-mock`. No test can reach
the live API: an unregistered URL raises. `now` is passed in, and so are the
pacer's clock and sleep. The fixtures in `tests/fixtures/` were recorded from the
four APIs on 2026-11-28 for Delhi and Madrid, and cut to 48 or 96 hours
(`tests/conftest.py` says how). They cover each resource's parsing and keys; a
rerun in the same hour and in the next; `issued_at` flooring; the `dev` subset;
the weights, including the published examples; the budget's stop and resume; the
batches, and a failure between them; a response that is not in UTC, ragged, with
a missing, extra, null or non-numeric value; and the retry, its exhaustion for a
429, a 5xx and a timeout, and a 400 that is not retried. A test of the committed
city list asserts its variety, including a class from each Köppen group, and a class outside
the legend fails the load.

Checks as CI runs them:

```sh
uv run --project data/sources/open_meteo --locked ruff format --check data/sources/open_meteo
uv run --project data/sources/open_meteo --locked ruff check data/sources/open_meteo
uv run --project data/sources/open_meteo --locked mypy --config-file data/sources/open_meteo/pyproject.toml data/sources/open_meteo
uv run --project data/sources/open_meteo --locked pytest data/sources/open_meteo
```

## Attribution

Weather data by [Open-Meteo.com](https://open-meteo.com/), CC BY 4.0
([licence](https://open-meteo.com/en/license)). Air quality is
[CAMS](https://atmosphere.copernicus.eu/) data, Copernicus Atmosphere Monitoring
Service information, modified by Open-Meteo. Place names, coordinates, elevations
and populations are from [GeoNames](https://www.geonames.org/), CC BY 4.0, through
Open-Meteo's geocoding. The Köppen-Geiger classes are from Beck et al. (2023), *Scientific
Data* 10, 724, [doi:10.1038/s41597-023-02549-6](https://doi.org/10.1038/s41597-023-02549-6),
CC BY 4.0 (the 1991-2020 map at 1 km, read at each city). The free tier is for non-commercial use; a change of terms
or of the quota stops ingestion, loudly. The pages that show the data must carry
these credits.

## Known limits

- **Pollen is European only.** Outside the CAMS European domain the pollen columns
  are null; in Madrid they are zero out of season.
- **ERA5 has no UV index.** Its table has no such column.
- **Air quality is about 45 km outside Europe** (the global CAMS model; Europe is
  11 km), and the two domains are not coupled, so a city near the boundary can
  jump. Its horizon is 5 days.
- **Each API snaps a city to its own grid cell,** with its own elevation, so
  temperature can differ between Forecast and ERA5 for the same city. The cell is
  not recorded in bronze.
- **The weight formula is inferred,** and the monthly quota is not in the ADR
  (above).
- **A quota spent mid-run fails the run,** after the batches already committed;
  nothing waits for tomorrow.
- **Two runs from one address share its quota, and nothing coordinates them.** Each
  paces itself to 300 weighted calls a minute, half the limit, so two runs at the same
  minute could reach it; the run queue keeps prod's Open-Meteo runs one at a time, and the
  retry outlasts a spent minute.
- **Forecasts older than the retention are not ours to replay.** Previous Runs serves
  what earlier issues said, by lead, but the project no longer loads it.
