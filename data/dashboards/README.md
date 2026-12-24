# data/dashboards/

The platform's dashboards, written as YAML for [dbt Charts](https://docs.dbtcharts.com/)
(`dbt-charts`, command `dct`) and rendered to one static HTML page per board
([ADR-0040](../../docs/adr/0040-dbt-charts-for-the-dashboards.md)). A board is
plain SQL over the warehouse's gold tables plus a description of the charts;
`dct` runs the SQL against the lake and draws the page.

This is M4's first slice, and its publishing path: the project, the gate that
keeps a wrong page from passing CI, and the Dagster job `dashboards` that renders
the boards against the real lake after each pipeline run and uploads them to an
R2 bucket ([ADR-0044](../../docs/adr/0044-per-job-credentials-and-the-dashboards-publishing-path.md);
the job's code is `data/orchestration/lagom_orchestration/dashboards.py`).
The job runs in prod since 2026-11-15 (and in staging until it was retired, [ADR-0060](../../docs/adr/0060-one-environment-merge-to-prod.md)), after each pipeline run. It is the path the dashboards take: a server of our own was designed between
2026-11-12 and 2026-11-14 and then stopped
([ADR-0042](../../docs/adr/0042-the-dashboards-return-to-dbt-charts.md)).

| Path | What it is |
|---|---|
| `partials/earthquakes.yml` | What the earthquakes boards share: the look, the queries and the charts. Not a board: it is outside `charts/`, so nothing renders it on its own |
| `charts/earthquakes.yml` | The first board: the earthquakes of the last 30 UTC days, the partial plus the table of the largest and the notes on the numbers |
| `charts/earthquakes_short.yml` | The same board without the table and the notes, for an article on ofantini.com to frame; its own layout over the same partial, checked like the full one |
| `charts/endurance_atlas.yml` | The Global Endurance Atlas of the Outdoor Endurance Monitor ([ADR-0057](../../docs/adr/0057-outdoor-endurance-monitor.md)): the next 48 hours of each city's newest forecast, for running and for cycling, by the rule engine's models A and B. Its own board, with no partial: nothing else shares its queries |
| `dbt_charts.yml` | The project: the source the boards read, `lake`, through the dbt `lake` target |
| `profiles.yml` | The connection `dct` and the job's `dbt docs generate` use: the warehouse's `lake` target plus the secret's `scope` ([why](#known-limits)), attached read-only |
| `check_boards.py` | The gate: compares a render with gold, and fails where `dct render` does not |
| `ci/page_requests.py` | CI's browser check: opens each published page with the network log on and fails on a request to another origin |
| `tests/` | The gate's tests, the browser check's, and a real render of the CI fixture as their fixture |

## The flow

```
gold in the lake → dbt parse → dct validate → dct render → check_boards.py
```

1. **Gold** is what Dagster's `dbt build` made in the lake. A board reads only
   gold, through `{{ ref('fct_earthquakes') }}`: it filters and aggregates
   gold's columns and defines no business rule of its own (the classes, the
   region and the counts are gold's).
2. **`dbt parse`** writes `data/warehouse/target/manifest.json`, which `dct`
   resolves `ref()` against. It opens no connection.
3. **`dct validate --strict --warehouse`** checks the YAML and describes every
   query against the lake, so a column that does not exist fails here. `--strict`
   turns warnings into failures; without it, a lake that cannot be reached is
   only a warning.
4. **`dct render`** runs every query and writes the page (`--format html`). The
   same render with `--format data` writes the rows the page was drawn from, for
   the next step. `--no-cache` always: a cached result is not a render of this lake.
5. **`check_boards.py`** reads the rows and the lake and fails, with one line per
   problem, when:
   - any query on the board returned zero rows (`dct render` only warns and exits 0);
   - any column of any query the board draws differs from what gold holds over
     the same window, compared in the order the page draws it: the headline
     figures (earthquakes, largest magnitude, magnitude 4.0 or more, reviewed
     share, the two times in the first line), each bar of the daily chart by
     day and class, the class and depth charts, the top 15 regions, every
     circle on the map, and the 100 rows of the table;
   - the events per UTC day differ from `sum(event_count)` of
     `agg_earthquakes_daily_region`, the count of magnitude 4.0 or more from its
     `sum(count_magnitude_4_plus)`, or the top regions from its counts summed per
     region (a second path: the board reads `fct_earthquakes`);
   - the Global Endurance Atlas differs from gold in any column of any query it draws: the
     headline (cities judged and followed, the oldest and newest issue), each city of the
     two maps and tables (country, Köppen, ACSM region, the favourable hours in 24 and 48,
     the longest window, the rule that most often made an hour unfavourable, the position),
     the agreement of models A and B for each sport (counts and shares), and the hours B is
     worse by each rule A lacks. Gold is read apart from the board's way: a city's
     favourable hours are summed from the windows of `fct_endurance_window`, not counted in
     the hours the board counts; the rule that set "unfavourable" is looked for in each rule
     of `dim_endurance_rule`; the levels of the two models are paired by grouping, not by a
     join;
   - a board has no comparison in `BOARD_CHECKS`, or its render lacks a query.

   Not compared: the earthquakes table's constant `usgs_page` label, the boards' static
   text, and how a chart draws its rows. The window is restated in the check, apart
   from the board's: the last 30 UTC days up to the latest earthquake in gold.
   The reviewed share is compared to 1e-9, because the board and the check divide
   in different types.

## In the cluster

The image `lagom-orchestration` carries `charts/`, `partials/`, `dbt_charts.yml`, `profiles.yml`
and `check_boards.py`, and `dct`. The job `dashboards` runs the same commands as
CI, against the cluster's lake:

1. `dct validate --strict --warehouse`, `dct render` (HTML and rows) and
   `check_boards.py`, as above. The lake is attached **read-only** (`read_only:
   true` in `profiles.yml`, and `attach_lake(read_only=True)` in the check) as the
   catalog role `lake_reader`, whose password is `PGPASSWORD` and not part of the
   connection string. The dbt manifest is the one the image's build wrote.
2. The **watermark**: the board's `style.timestamp` prints `Page built at <UTC
   time>` above the title. The step fails a page that has the marker zero or
   twice, or a time more than 15 minutes from now. If you change the format in a
   board, change `WATERMARK` in `dashboards.py`; a test keeps them together.
3. The **upload** of each page to the environment's bucket, `Content-Type:
   text/html; charset=utf-8` and `Cache-Control: public, max-age=300`, then the
   removal of `.html` objects that are no longer boards. A page is one file that
   loads nothing from outside, so nothing else is uploaded.

4. **dbt's documentation**, after the reports (the same Pod, the second asset
   `dashboards/docs`): `dbt docs generate --static` with this directory's
   `profiles.yml` (`lagom_dashboards`, read-only), checked, then uploaded as
   `docs/index.html` with the same type and cache header. dbt's unbuilt icon
   link is replaced by an embedded icon (the job fails if dbt's tag is not
   there exactly once). Usage statistics are
   off (`DO_NOT_TRACK=1`: ADR-0044 decision 9 is about `dct`), and the page is
   refused if they are on, the catalog is incomplete, or its markup loads a
   script, stylesheet, image or frame from another host (a best-effort guard on
   dbt's page shape, below). If it fails, the reports are already current
   ([ADR-0056](../../docs/adr/0056-the-data-console.md)).

Reports and documentation have one prefix each: the reports at the bucket's
root, the documentation under `docs/`. Each upload lists and deletes only the
`.html` keys directly under its own, and every object is checked, before it
leaves, for the value of a credential or endpoint the Pod holds.

`dct` and `dbt` run with the lake's variables and nothing else: not the bucket's token,
not the ping URL. Telemetry is on there (below); every command has a timeout.
What the step proves and what is still to verify after a pin are in
[`runbook.md`](../../docs/runbook.md#the-dashboards-publishing-path).

## Run it locally

Everything runs in a container; nothing is installed on your machine. From the
repository root, with Docker running. The lake is built from the CI fixture
(hand-made rows, no real data) in the container's `/tmp`, and the rendered
files land in `/tmp/lagom-dashboards` on your machine:

```sh
mkdir -p /tmp/lagom-dashboards
docker run --rm --name lagom-dbtcharts-render -v "$PWD:/repo" -w /repo \
  -v /tmp/lagom-dashboards:/out \
  -e HOME=/tmp/home -e UV_PROJECT_ENVIRONMENT=/tmp/venv -e UV_LINK_MODE=copy \
  -e PYTHONDONTWRITEBYTECODE=1 -e DO_NOT_TRACK=1 \
  -e PYTHONPATH=data/dashboards:data/orchestration \
  -e LAGOM_LAKE_METADATA_SCHEMA=main -e LAGOM_R2_ACCESS_KEY_ID=local-placeholder \
  -e LAGOM_R2_SECRET_ACCESS_KEY=local-placeholder \
  -e LAGOM_R2_ENDPOINT=https://local-placeholder.invalid \
  ghcr.io/astral-sh/uv:python3.13-bookworm-slim sh -euc '
    export LAGOM_LAKE_CATALOG="ducklake:/tmp/lake/catalog.ducklake"
    export LAGOM_LAKE_DATA_PATH="/tmp/lake/data/"
    mkdir -p /tmp/home /tmp/lake
    u="uv run --project data/orchestration --locked --group dashboards"
    $u python data/warehouse/ci/load_fixture.py
    # The order of an open_meteo_live run: the forecast gold, the verdicts, then every model.
    $u dbt build --target lake --no-partial-parse --indirect-selection cautious \
      --select "+fct_forecast_hourly +dim_endurance_city +fct_conditions_hourly" \
      --project-dir data/warehouse --profiles-dir data/warehouse
    $u python data/warehouse/ci/store_verdicts.py
    $u python data/warehouse/ci/store_study.py
    $u dbt build --target lake --no-partial-parse \
      --project-dir data/warehouse --profiles-dir data/warehouse
    $u python - <<PY
from lagom_orchestration.lake import attach_lake
attach_lake().execute("CALL ducklake_flush_inlined_data(\x27lake\x27)")
PY
    $u dbt parse --target lake \
      --project-dir data/warehouse --profiles-dir data/warehouse
    export TZ=Pacific/Auckland
    $u dct validate --strict --warehouse data/dashboards/charts \
      --project-dir data/dashboards
    for format in html data; do
      $u dct render data/dashboards/charts/*.yml --project-dir data/dashboards \
        --no-cache --ignore-warning WARN-CATEGORY-COLOR-PIN-UNSEEN --format $format \
        --output "/out/{stem}.$format"
    done
    $u python data/dashboards/check_boards.py /out/*.data
  '
```

It is the job `dashboards (render)` of [`ci.yml`](../../.github/workflows/ci.yml),
step for step; the CI job also lints, type-checks and tests `check_boards.py`
(with `ruff`, `mypy` and `pytest` from the orchestration project), checks
the metadata contract (`docs/data.md`) and builds dbt's documentation as the job
does, and checks that the pages load nothing from outside: by a text search over
the reports, and by opening every page, documentation included, in a real browser
(`ci/page_requests.py`). The browser's net log says who initiated each request
(`URL_REQUEST_START_JOB`'s `initiator`): the page's origin for what the page
caused, "not an origin" for the browser's own. A request the page caused to
another origin fails; the browser's own are not looked at, and no host is
allowlisted. The browser is Chrome on the runner; the script takes any
Chromium-based browser as its first argument. The browser check is the full
one for the documentation page; the job's own markup check is a best-effort
guard on dbt's page shape. The flush step writes gold out as
Parquet files: DuckLake keeps a table of up to 10 rows in its catalog, and the
fixture's daily aggregate has 10, so it would be read from the catalog and not
from files, as it is not in the cluster. `TZ=Pacific/Auckland` runs the validation, the
render and the check 13 hours from UTC. `dct` runs its queries in UTC whatever
the machine's zone, so this does not test the board's `at time zone 'UTC'`; it
tests that the check's own reading of gold does not depend on the zone.
`dbt` writes `target/` and `logs/` under `data/warehouse/`; both are ignored
by Git. `dct` writes nothing inside the repository when `--output` is given.

Open `/tmp/lagom-dashboards/earthquakes.html` in a browser. To look at a board
as a picture without a browser, render `--format png` the same way.

Against a real lake, set `LAGOM_LAKE_CATALOG`, `LAGOM_LAKE_DATA_PATH` and the
`LAGOM_R2_*` variables to its values instead (the table in
[`data/orchestration/README.md`](../orchestration/README.md)),
and skip the first three commands. The R2 case is tested only by the job's runs in
the cluster.

## Add a board

1. Write `charts/<name>.yml`. Set `id: <name>` and `source: lake`; read gold
   with `{{ ref('<model>') }}`; give every query a purpose in a comment. The
   YAML reference is `dct skills chart`, `dct examples`, and
   [docs.dbtcharts.com](https://docs.dbtcharts.com/).
2. Add its comparison to `BOARD_CHECKS` in `check_boards.py`, and tests that
   fail when it is wrong. A board with no comparison fails the check.
3. Run the flow above. Look at the PNG: the checks prove the numbers, not the
   look.

A file whose name starts with `_` is a fragment (a theme, a shared block), not
a board: `dct validate` does not treat it as one.

## What the gate proves, and what it does not

Proves, on the CI fixture: the boards are valid YAML for this version of `dct`;
every query runs against a DuckLake whose gold is in Parquet files; no query is
empty; every column of every query the board draws is what gold holds over the
same window; the edge of the 30-day window (the fixture has an earthquake a
second inside it and one a second outside); and the page is one file that loads
nothing from outside (no script, stylesheet, image or frame by address, no
`@import`, no `url()` to another host; a missing or empty page fails).

Does not prove:

- **Real data.** The fixture has 12 earthquakes, 11 of them in the window. A real window has thousands:
  how many bars, circles and rows a board can carry, and how long and how much
  memory a render takes, are known only from a render on real data. On the
  fixture, one render takes about 4 s and a peak of about 0.7 GB, and a window of
  3,500 synthetic events took the same (2026-11-10). The cluster budget
  ([Platform resource budget](../../docs/platform.md#resource-budget)) has no
  line for it yet.
- **The Atlas on real data.** The fixture has two cities. Prod has 203, so each sport's table has
  203 rows and its map 203 points, and an issue is 168 hours; how long and how much memory the
  render takes with them, and how the map reads, are known from the renders in staging
  (5 cities, until it was retired) and prod only.
- **How the page looks** in a browser. CI draws no picture; the legend, the
  labels and the map are reviewed by eye.
- **Publishing.** CI uploads nothing and uses no secret. The upload is tested
  against botocore's stubber (parameters, order, failures), not against R2.
- **The R2 path.** The secret's scope is the lake's data path, which in the
  cluster is a bucket. Tested with a directory only.
- **A comparison that is not written.** The check covers what the earthquakes
  boards and the Atlas draw; a new query or column is unchecked until its comparison is added.
- **The board's own `at time zone 'UTC'`.** `dct` runs queries in UTC (the board's
  `regional.time_zone`, UTC by default), so removing the conversions from the
  board changes nothing, even rendered in another zone, and nothing can fail.
  They stay as the board's statement of what it means.

## The Global Endurance Atlas

One board, `charts/endurance_atlas.yml`, over four gold models: `fct_endurance_verdict_hourly`,
`fct_endurance_window`, `dim_endurance_city` and `dim_endurance_rule`. It has no variables.
"The next 48 hours" is each city's own newest issue plus 48 hours, not the clock, so an old
page shows its issue and the first line says which: the oldest and newest issue among the
cities. The page is rebuilt after each `usgs` run, not each Open-Meteo run, so its issue can be
about 12 hours old.

- **Per sport,** a map and a table (one row for each city, from model B: the favourable hours
  in the next 24 and 48, the longest favourable window that starts in the 48 hours with its
  whole length, and the rule that most often made an hour unfavourable, the first by name on
  a tie), two figures (the hours where A and B agree, and where B is worse) and a bar of the
  hours B is worse by each rule A lacks. The map colours each city by its favourable hours
  in the next 24: `dct` colours a map by a value (`color: favourable_24h`, a gradient) and
  the page uses a `point_map` for it, since a map sized by the same value would draw a city
  with no favourable hour as nothing.
- **Every query returns a row,** or the gate fails the whole job: a city with no verdict is
  not a row (and `reconcile_verdicts_vs_forecast` already fails the build), and the chart of
  the rules A lacks lists each of them with 0 hours when it decided none.
- **A and B.** "Agree" is the same level (not judged on both counts as agreeing); "B worse" is a
  higher level for B where both judge the hour, which means a rule A lacks reached it (B has
  every rule A has). Hours where only B is not judged are neither.
- **The notes on the page** say who the levels are for (a healthy, recreational adult who is
  not acclimatized), that the wind limits are Lagom's own mapping of the Hong Kong Observatory's
  Beaufort table, that NowCast is applied to a forecast by assumption, that not judged is never
  favourable, and link [ADR-0058](../../docs/adr/0058-the-endurance-rule-set.md).
- **`{{ queries.x }}` carries its own alias** (its name) in dct: the board's queries call each
  other by those names and write no `AS`. A query that mixes `ref()` with other queries makes
  `dct validate --strict` warn that it cannot check the columns, so the board's queries that
  join other queries read gold in a query of their own first (`city_list`).
- **CI's data.** The fixture's newest forecast issue is 49 hours long and the verdicts are
  stored by the real engine step before the models are built
  ([warehouse README](../warehouse/README.md#tests)), so every query of the board returns
  rows in CI; the render in `tests/fixtures/endurance_atlas.data.json` is the pinned format.
  `tests/test_check_atlas.py` runs the board's own SQL and the check on a hand-made gold with
  ties, a window that starts at the edge of the 48 hours, hours not judged and a city with no
  verdict, and breaks one figure at a time.

## A static page: no filters

The page is one HTML file with the data in it. Its filter controls (date range,
region, class) do not filter in that form: they only render the state the page
was built with. A control that cannot filter must not be shown, so the boards
have none and no `variables:`. Every cut of the data is a chart of its own, and
a window is written in the SQL (the last 30 UTC days up to the latest earthquake
in gold, so a stalled pipeline shows its last 30 days, not an empty page).
Adding interactivity means another tool ([ADR-0040](../../docs/adr/0040-dbt-charts-for-the-dashboards.md)).

The default footer stamp, "Data as of <time>", is the render's clock, not the
data's. It is replaced by the watermark `Page built at <UTC time>`
(`style.timestamp`, at the top of the page), which says when the page was built
and, because the job checks it, that the page is not a stale one. The page's
first line gives the times of the data itself: the latest earthquake and the
latest USGS revision, in UTC. The footer's "made with dbt Charts" stays.

## Telemetry

`dct` sends anonymous usage statistics to dbt Labs unless `DO_NOT_TRACK=1` is
set. Two events per command: the command's name (never its arguments), the
`dbt-charts` and Python versions, the operating system's name, a hash of the dbt
project's name, a random user id kept in `~/.dbt/.user.yml`, and on the end event
the result and duration. Never board contents, queries, paths or credentials.
It is on by default and was seen to send two requests per command in the spike;
with `DO_NOT_TRACK=1` it sent none, and the user file is not created. The CI job
and the commands above set it, as the orchestration image does. The setting
belongs to the shell, not to the project: set it wherever `dct` runs.

**In the cluster it is on, by the operator's choice**
([ADR-0044](../../docs/adr/0044-per-job-credentials-and-the-dashboards-publishing-path.md),
decision 9): the job starts `dct` without `DO_NOT_TRACK`, whatever the image sets
for the other tools, and gives every command a timeout, so a telemetry request
that never answers kills the command and fails the run with its name instead of
hanging it. Whether the node's network lets it through, and how long it takes,
was read from the first staging run; if it ever fails or stalls a render,
`DO_NOT_TRACK=1` goes back.

## Known limits

- **Beta.** `dbt-charts` is pre-1.0 and pinned to `0.11.1`
  (`data/orchestration/pyproject.toml`, group `dashboards`). Its syntax can
  change between versions; `dct migrate` rewrites older boards. It is developed
  in a private repository and mirrored; pull requests are not accepted.
- **`dct render` exits 0 when a query returns nothing.** It prints
  `WARN-QUERY-RETURNED-ZERO-ROWS` and writes an empty chart (a map with no rows
  is an error, exit 1). `check_boards.py` is what fails it. `dct validate`
  without `--warehouse` does not see a missing column; without `--strict`, a lake
  it cannot reach is only a warning.
- **The shared profile does not work on Parquet.** `dct` locks DuckDB's file
  access to the attached catalog and to the secrets' scopes. The warehouse's
  `lake` target has a secret with no scope, so reading a gold table that has
  Parquet files fails (`file system operations are disabled by configuration`),
  and `dct validate --warehouse` still passes. `profiles.yml` here adds the scope.
  Found when the first board met a lake bigger than the fixture; an earlier look
  at the fixture's 10-row gold, which DuckLake keeps in the catalog, had not
  shown it.
- **A failed attach prints the catalog's connection string,** password
  included. Seen in the spike. The cluster step has the defences of
  [ADR-0040](../../docs/adr/0040-dbt-charts-for-the-dashboards.md): the password is
  not in the string (`PGPASSWORD`; a failed attach against a real Postgres printed
  neither the right nor the wrong password, 2026-11-14), the role is read-only, the
  step's errors go through `redact_secrets`, and the password can be rotated (runbook).
  The check goes through `attach_lake`, which redacts.
- **Legends cannot be ordered on stacked bars and maps.** `style.legend.values`
  orders the legend of a plain bar chart and has no effect on a stacked one or
  on a map. A stacked bar's legend follows the stack, top to bottom: great first,
  with micro at the bottom of the bars. The map has no class colours and so no
  class legend; the size says the magnitude. The class and depth charts name
  each bar on the axis and have no legend.
- **The map's size legend cannot be hidden.** dct 0.11.1 draws it even with
  `legend.visible: false`. It is titled "Circle area", the column the circles
  are sized by, (magnitude - 3) squared, and the map's subtitle reads those
  values back into magnitudes.
- **A map circle's card shows its coordinates twice,** as the map's channels
  and as columns; dct 0.11.1 offers no way to leave them out of a map's card.
  They are rounded to a tenth of a degree, so they read short.
- **The site's look, not its fonts.** The board takes ofantini.com's paper, ink
  and accent colours. Its fonts (Archivo, IBM Plex Mono) are not embedded: a
  page that loads nothing can only use the fonts dct ships, so the board uses
  Inter and Source Code Pro, the nearest of them.
- **No zoom or pan on the map**, and none of the page's controls beyond the
  table's pages.
- **The Atlas's colour scale is the data's range.** `dct` draws a map's gradient from the
  smallest to the largest value on the page (a `min` and `max` are refused), so the same shade
  means different hours on the running and the cycling map, and on two days.
- **A class absent from the window** is absent from the legend, and `dct` warns
  that a colour is pinned for it; the render commands ignore
  `WARN-CATEGORY-COLOR-PIN-UNSEEN` for that reason. A new class in gold needs
  its colour added to the board.
- **DuckDB is not pinned by `dbt-charts`.** It works on the repository's 1.5.6;
  the orchestration project holds it below 2.
