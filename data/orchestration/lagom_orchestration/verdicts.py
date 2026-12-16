"""The verdicts of a forecast issue, computed and stored in the lake (ADR-0058, decision 9).

Each `open_meteo_live` run ends here: it reads every city's newest issue from
`gold.fct_forecast_hourly`, judges its hours with the endurance rule engine for models A
and B, and writes two tables of gold (ADR-0064):

- `endurance_verdict_by_issue`, one row for each (city, issue, hour, model, sport): every issue's
  verdicts, deleted by `lake_maintenance` after the forecasts' own retention.
- `endurance_verdict_kept`, one row for each (city, hour, model, sport, horizon), for ever: the
  hour's `final` verdict (from the newest issue at or before the hour) and its `day_before`
  verdict (from the newest issue at or before 24 hours earlier).

**Why the kept table can be written one issue at a time.** Issues only grow: each is newer
than the last. When issue I is stored, every hour at or after I has I as its newest issue so
far, so `final` is overwritten for those hours; `day_before` is overwritten for the hours at
or after I + 24 h, whose newest issue at or before 24 hours earlier is now I. An hour before I
is not in the issue, so it keeps the last issue at or before it: when the hour passes, `final`
stops changing, with no job to close it. A row is overwritten only by an issue that is not
older than its own, so storing an old issue late cannot take the place of a newer one.

**The air quality's lookback.** The US AQI of an hour reads the hours before it (the PM
NowCast 12, the 8-hour means 7). The issue's own hours start at the issue, so each city's
frame also holds the hours of the 12 before the issue from silver, which are judged and not
stored. Their weather is null: the engine does not need it to judge them, and their verdicts
are thrown away.

**One transaction, so a rerun is a no-op.** The issue's rows go to a temporary table first;
then one DuckLake transaction deletes and re-inserts the issue in `endurance_verdict_by_issue` and
replaces the kept rows. The same issue twice gives the same rows (`computed_at` apart), and a
failure in the middle leaves the tables as they were.
"""

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import duckdb
import numpy as np
from dagster import AssetExecutionContext, MetadataValue
from numpy.typing import NDArray

from lagom_orchestration.endurance.aqi import NOWCAST_HOURS
from lagom_orchestration.endurance.rules import (
    MODELS,
    SPORTS,
    VARIABLE_INPUTS,
    RuleSet,
    compute_variables,
    judge,
    load_rules,
)
from lagom_orchestration.lake import (
    VERDICT_HOURLY_TABLE,
    VERDICT_SCHEMA,
    _execute,
    _identifier,
    attach_lake,
    table_exists,
    table_has_rows,
)
from lagom_orchestration.memory import log_memory_peak

# DuckDB's memory limit and spill directory come from `attach_lake`, as for the maintenance.
# One thread: each DuckDB thread holds buffers of its own, and the step lasts a few seconds
# either way (2.3 s at prod's size, with one thread or ten; 45 MiB less resident with one).
DUCKDB_THREADS = 1

VERDICT_KEPT_TABLE = "endurance_verdict_kept"
HORIZONS = ("final", "day_before")
# The hours of an hour's day-before horizon: the newest issue at or before this long earlier.
DAY_BEFORE_HOURS = 24
# The hours before the issue that the air quality's windows read (NowCast: the hour and 11).
LOOKBACK_HOURS = NOWCAST_HOURS

# One double column for each rule variable of the seed (`endurance_rules.csv`). A variable that
# the engine computes and the seed uses has a column; a test fails if the two sets differ, so
# a new variable cannot be dropped silently. Model A's rows hold the variables of its rules; the
# rest of the columns are null.
VARIABLE_COLUMNS = (
    "wbgt_c",
    "us_aqi",
    "wind_chill_c",
    "precipitation_mm",
    "uv_index",
    "wind_speed_kmh",
    "wind_gusts_kmh",
)
# The columns of `endurance_verdict_by_issue`, in order, with DuckDB's types. The kept table adds
# `horizon`.
HOURLY_COLUMNS: tuple[tuple[str, str], ...] = (
    ("city_id", "VARCHAR"),
    ("issued_at", "TIMESTAMPTZ"),
    ("valid_at", "TIMESTAMPTZ"),
    ("model", "VARCHAR"),
    ("sport", "VARCHAR"),
    ("level", "VARCHAR"),
    ("deciding_rules", "VARCHAR[]"),
    ("unjudged_rules", "VARCHAR[]"),
    ("rule_version", "VARCHAR"),
    *((name, "DOUBLE") for name in VARIABLE_COLUMNS),
    ("computed_at", "TIMESTAMPTZ"),
)
KEPT_COLUMNS: tuple[tuple[str, str], ...] = (*HOURLY_COLUMNS, ("horizon", "VARCHAR"))
# What identifies a kept row (with its horizon): the verdict of one hour.
HOUR_KEY = ("city_id", "valid_at", "model", "sport")

# The columns the frame takes from gold, and which of them the air quality's lookback supplies.
POLLUTANT_COLUMNS = tuple(sorted(VARIABLE_INPUTS["us_aqi"]))
INPUT_COLUMNS = tuple(sorted(set().union(*VARIABLE_INPUTS.values())))
WEATHER_COLUMNS = tuple(name for name in INPUT_COLUMNS if name not in POLLUTANT_COLUMNS)
CITY_COLUMNS = ("latitude", "longitude", "acsm_heat_region")

STAGING = "new_verdicts"
SOURCE = "verdict_arrays"
FORECAST_MODEL = "gold.fct_forecast_hourly"
CITY_MODEL = "gold.dim_endurance_city"
AIR_QUALITY_MODEL = "silver.stg_open_meteo__air_quality"


class VerdictError(RuntimeError):
    """The issue cannot be judged or stored, and the message says why."""


@dataclass(frozen=True)
class Issue:
    """The frame the engine judges: each city's newest issue and the lookback before it."""

    columns: dict[str, NDArray[Any]]
    # The issue of each row's city, and whether the row is a lookback hour (judged, not stored).
    issued_at: NDArray[np.datetime64]
    lookback: NDArray[np.bool_]

    @property
    def hours(self) -> int:
        return int((~self.lookback).sum())

    @property
    def cities(self) -> int:
        return len(set(self.columns["city_id"][~self.lookback].tolist()))


@dataclass(frozen=True)
class Written:
    """What one run stored, for the log."""

    # The rows moved from the schema `endurance` by table, or None (`move_legacy_tables`).
    moved: dict[str, int] | None
    cities: int
    hours: int
    # Rows of `endurance_verdict_by_issue` by model and level ("not judged" for a null level).
    by_model_level: dict[tuple[str, str], int]
    wbgt_not_converged: int
    latest_issue: datetime


def table_statements(alias: str = "lake") -> list[str]:
    """The SQL that creates the schema and the two tables when they are missing."""
    schema = f"{_identifier(alias)}.{_identifier(VERDICT_SCHEMA)}"

    def create(table: str, columns: tuple[tuple[str, str], ...]) -> str:
        body = ", ".join(f"{_identifier(name)} {sql_type}" for name, sql_type in columns)
        return f"CREATE TABLE IF NOT EXISTS {schema}.{_identifier(table)} ({body})"

    return [
        f"CREATE SCHEMA IF NOT EXISTS {schema}",
        create(VERDICT_HOURLY_TABLE, HOURLY_COLUMNS),
        create(VERDICT_KEPT_TABLE, KEPT_COLUMNS),
    ]


# Until ADR-0064 the two tables lived in a schema of their own, `endurance`, outside the layers.
# The first run after the change moves them into gold; the move goes once prod has run it.
LEGACY_VERDICT_SCHEMA = "endurance"
LEGACY_TABLES = (
    ("verdict_hourly", VERDICT_HOURLY_TABLE, HOURLY_COLUMNS),
    ("verdict_kept", VERDICT_KEPT_TABLE, KEPT_COLUMNS),
)


def move_legacy_tables(
    connection: duckdb.DuckDBPyConnection, alias: str = "lake"
) -> dict[str, int] | None:
    """Move the verdicts from the schema `endurance` into gold; return the rows moved by table.

    None when there is nothing to move. The gold tables must exist and be empty: rows in both
    places mean something else wrote them, and the step stops instead of choosing. One
    transaction copies both tables, compares the counts and drops the old schema, so a failure
    leaves everything where it was and the next run tries again.
    """
    legacy = [
        table_exists(connection, LEGACY_VERDICT_SCHEMA, old, alias) for old, _, _ in LEGACY_TABLES
    ]
    if not any(legacy):
        return None
    if not all(legacy):
        raise VerdictError(
            f"the schema {LEGACY_VERDICT_SCHEMA} holds only some of "
            f"{[old for old, _, _ in LEGACY_TABLES]}: move them by hand"
        )
    for _, new, _ in LEGACY_TABLES:
        if table_has_rows(connection, VERDICT_SCHEMA, new, alias):
            raise VerdictError(
                f"{VERDICT_SCHEMA}.{new} already has rows and {LEGACY_VERDICT_SCHEMA} still "
                "exists: the move would mix them"
            )
    lake = _identifier(alias)
    old_schema = f"{lake}.{_identifier(LEGACY_VERDICT_SCHEMA)}"
    new_schema = f"{lake}.{_identifier(VERDICT_SCHEMA)}"
    moved: dict[str, int] = {}
    connection.execute("BEGIN TRANSACTION")
    try:
        for old, new, columns in LEGACY_TABLES:
            names = ", ".join(_identifier(name) for name, _ in columns)
            source = f"{old_schema}.{_identifier(old)}"
            target = f"{new_schema}.{_identifier(new)}"
            _execute(connection, f"INSERT INTO {target} ({names}) SELECT {names} FROM {source}")
            counts = [
                _execute(connection, f"SELECT count(*) FROM {name}").fetchone()
                for name in (source, target)
            ]
            if counts[0] is None or counts[0] != counts[1]:
                raise VerdictError(f"moving {source} to {target} gave the counts {counts}")
            moved[new] = int(counts[0][0])
            _execute(connection, f"DROP TABLE {source}")
        _execute(connection, f"DROP SCHEMA {old_schema}")
    except BaseException:
        connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")
    return moved


def _issue_query(alias: str) -> str:
    """The issue's hours with their city, and the air quality of the hours before it.

    Both parts list the same columns in the same order. A lookback hour has no weather: only
    the pollutants, which the air quality's windows read.
    """
    lake = _identifier(alias)
    inputs = ", ".join(INPUT_COLUMNS)
    city = ", ".join(CITY_COLUMNS)
    issue_inputs = ", ".join(f"f.{name}::DOUBLE AS {name}" for name in INPUT_COLUMNS)
    issue_city = ", ".join(f"c.{name}::DOUBLE AS {name}" for name in CITY_COLUMNS)
    lookback_inputs = ", ".join(
        f"a.{name}::DOUBLE" if name in POLLUTANT_COLUMNS else "NULL::DOUBLE"
        for name in INPUT_COLUMNS
    )
    return f"""
        WITH issue AS (
            SELECT f.city_id, f.issued_at, f.valid_at, {issue_inputs}, {issue_city}
            FROM {lake}.{FORECAST_MODEL} AS f
            JOIN {lake}.{CITY_MODEL} AS c ON f.city_id = c.city_id
        )
        SELECT city_id, timezone('UTC', issued_at) AS issued_at,
               timezone('UTC', valid_at) AS valid_at, false AS lookback, {inputs}, {city}
        FROM issue
        UNION ALL
        SELECT i.city_id, timezone('UTC', i.issued_at), timezone('UTC', a.valid_at), true,
               {lookback_inputs}, {", ".join(f"i.{name}" for name in CITY_COLUMNS)}
        FROM (SELECT DISTINCT city_id, issued_at, {city} FROM issue) AS i
        JOIN {lake}.{AIR_QUALITY_MODEL} AS a
          ON a.city_id = i.city_id
         AND a.valid_at < i.issued_at
         AND a.valid_at >= i.issued_at - INTERVAL {LOOKBACK_HOURS} HOUR
        ORDER BY city_id, valid_at
    """


def _floats(array: Any) -> NDArray[np.float64]:
    """A fetched column as floats, a null as NaN (DuckDB hands nullable columns over masked)."""
    return np.ma.filled(np.ma.asarray(array).astype(float), np.nan)


def read_issue(connection: duckdb.DuckDBPyConnection, alias: str = "lake") -> Issue:
    """Each city's newest issue from gold, and the air quality of the hours before it.

    An empty gold table is an error, not an empty run: a model that built nothing must not
    pass for a run with nothing to judge.
    """
    fetched = connection.execute(_issue_query(alias)).fetchnumpy()
    lookback = np.asarray(fetched.pop("lookback"), dtype=bool)
    if lookback.all():
        raise VerdictError(
            f"{FORECAST_MODEL} has no rows (or none of its cities is in {CITY_MODEL}): "
            "there is no issue to judge"
        )
    issued_at = np.asarray(fetched.pop("issued_at"))
    columns: dict[str, NDArray[Any]] = {
        "city_id": np.asarray(fetched["city_id"]),
        "valid_at": np.asarray(fetched["valid_at"]),
    }
    for name in (*INPUT_COLUMNS, *CITY_COLUMNS):
        columns[name] = _floats(fetched[name])
    own = ~lookback
    pairs = set(zip(columns["city_id"][own].tolist(), issued_at[own].tolist(), strict=True))
    if len(pairs) != len({city for city, _ in pairs}):
        raise VerdictError(f"{FORECAST_MODEL} holds more than one issue for a city")
    return Issue(columns=columns, issued_at=issued_at, lookback=lookback)


@dataclass(frozen=True)
class Rows:
    """The issue's verdicts, column by column, for models A and B and both sports.

    `deciding_rules` and `unjudged_rules` are the rule ids joined by a space ("" for none):
    DuckDB reads a column of strings from numpy in a moment, and a column of lists in minutes
    (34 seconds for one table of an issue at prod's size, 2026-12-05). A rule id has no space.
    """

    columns: dict[str, NDArray[Any]]
    wbgt_not_converged: int

    def __len__(self) -> int:
        return len(self.columns["city_id"])


def judge_issue(issue: Issue, ruleset: RuleSet) -> Rows:
    """Judge the frame for each model and sport, and keep the issue's own hours.

    The lookback hours are in the frame so that the air quality's windows are complete; their
    verdicts are not kept. Model A's variables are those of its rules, B's every one.
    """
    spaced = sorted(rule.rule_id for rule in ruleset.rules if " " in rule.rule_id)
    if spaced:
        raise VerdictError(f"a rule id has a space, which the stored rule lists use: {spaced}")
    own = ~issue.lookback
    count = int(own.sum())
    names = [name for name, _ in HOURLY_COLUMNS if name != "computed_at"]
    chunks: dict[str, list[NDArray[Any]]] = {name: [] for name in names}
    not_converged = 0
    for model in MODELS:
        needed = {rule.variable for rule in ruleset.for_model(model)}
        variables, _ = compute_variables(issue.columns, needed)
        judgement = judge(issue.columns, ruleset, model)
        not_converged += judgement.wbgt_not_converged
        for sport in SPORTS:
            verdict = judgement.verdicts[sport]
            chunk: dict[str, NDArray[Any]] = {
                "city_id": issue.columns["city_id"][own],
                "issued_at": issue.issued_at[own],
                "valid_at": issue.columns["valid_at"][own],
                "model": np.full(count, model, dtype=object),
                "sport": np.full(count, sport, dtype=object),
                "level": np.array(verdict.level_names(), dtype=object)[own],
                "deciding_rules": _joined(verdict.deciding_rules, own),
                "unjudged_rules": _joined(verdict.unjudged_rules, own),
                "rule_version": np.full(count, ruleset.version, dtype=object),
            }
            for name in VARIABLE_COLUMNS:
                # NaN, which DuckDB reads from numpy as null, where the model does not use it.
                chunk[name] = variables[name][own] if name in variables else np.full(count, np.nan)
            for name in names:
                chunks[name].append(chunk[name])
    return Rows(
        columns={name: np.concatenate(parts) for name, parts in chunks.items()},
        wbgt_not_converged=not_converged,
    )


def _joined(rule_ids: list[tuple[str, ...]], keep: NDArray[np.bool_]) -> NDArray[Any]:
    joined = np.empty(len(rule_ids), dtype=object)
    joined[:] = [" ".join(ids) for ids in rule_ids]
    return joined[keep]


def _stage(connection: duckdb.DuckDBPyConnection, rows: Rows, computed_at: datetime) -> None:
    """Put the rows in a temporary table, whole, from the arrays.

    DuckDB reads a dictionary of numpy arrays registered as a view. Timestamps are naive UTC
    there and are given their zone in SQL, so the session's time zone has no say; a NaN is a
    null; the rule lists are split from their strings.
    """
    selects = []
    for name, sql_type in HOURLY_COLUMNS:
        column = _identifier(name)
        if name == "computed_at":
            selects.append(f"?::TIMESTAMPTZ AS {column}")
        elif sql_type == "TIMESTAMPTZ":
            selects.append(f"timezone('UTC', {column}::TIMESTAMP) AS {column}")
        elif sql_type == "VARCHAR[]":
            selects.append(
                f"CASE WHEN {column} = '' THEN []::VARCHAR[] "
                f"ELSE string_split({column}, ' ') END AS {column}"
            )
        else:
            selects.append(f"{column}::{sql_type} AS {column}")
    connection.register(SOURCE, rows.columns)
    try:
        connection.execute(
            f"CREATE OR REPLACE TEMP TABLE {STAGING} AS SELECT {', '.join(selects)} FROM {SOURCE}",
            [computed_at],
        )
    finally:
        connection.unregister(SOURCE)


def _key_match(left: str, right: str) -> str:
    return " AND ".join(f"{left}.{name} = {right}.{name}" for name in HOUR_KEY)


def store_statements(alias: str = "lake") -> list[str]:
    """The SQL of the transaction that stores what `_stage` holds, in order.

    The `endurance_verdict_by_issue` rows of the staged (city, issue) pairs are replaced. For
    each horizon the kept rows of the staged hours are deleted if their issue is not newer than
    the staged one, and the staged rows are inserted where no kept row is left: the newest issue
    wins, whatever the order of the writes. `day_before` takes only the hours at or after the
    issue plus 24 hours.
    """
    base = f"{_identifier(alias)}.{_identifier(VERDICT_SCHEMA)}"
    hourly = f"{base}.{_identifier(VERDICT_HOURLY_TABLE)}"
    kept = f"{base}.{_identifier(VERDICT_KEPT_TABLE)}"
    names = [name for name, _ in HOURLY_COLUMNS]
    columns = ", ".join(_identifier(name) for name in names)
    staged = ", ".join(f"n.{_identifier(name)}" for name in names)
    statements = [
        f"DELETE FROM {hourly} AS h USING (SELECT DISTINCT city_id, issued_at FROM {STAGING}) AS n "
        "WHERE h.city_id = n.city_id AND h.issued_at = n.issued_at",
        f"INSERT INTO {hourly} ({columns}) SELECT {columns} FROM {STAGING}",
    ]
    for horizon in HORIZONS:
        applies = (
            "true"
            if horizon == "final"
            else f"n.valid_at >= n.issued_at + INTERVAL {DAY_BEFORE_HOURS} HOUR"
        )
        statements += [
            f"DELETE FROM {kept} AS k USING {STAGING} AS n WHERE k.horizon = '{horizon}' AND "
            f"{_key_match('k', 'n')} AND k.issued_at <= n.issued_at AND {applies}",
            f"INSERT INTO {kept} ({columns}, horizon) SELECT {staged}, '{horizon}' "
            f"FROM {STAGING} AS n WHERE {applies} AND NOT EXISTS ("
            f"SELECT 1 FROM {kept} AS k WHERE k.horizon = '{horizon}' AND {_key_match('k', 'n')})",
        ]
    return statements


def _transaction(connection: duckdb.DuckDBPyConnection, statements: list[str]) -> None:
    connection.execute("BEGIN TRANSACTION")
    try:
        for statement in statements:
            _execute(connection, statement)
    except BaseException:
        connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")


def compute_and_store(
    connection: duckdb.DuckDBPyConnection, ruleset: RuleSet, now: datetime, alias: str = "lake"
) -> Written:
    """Judge each city's newest issue and store its verdicts; see the module's docstring.

    `now` is the `computed_at` of every row. The tables are created when missing, outside the
    transaction (creating one twice is a no-op).
    """
    if now.tzinfo is None:
        raise ValueError(f"now must be timezone-aware (UTC); got naive {now.isoformat()}")
    for statement in table_statements(alias):
        _execute(connection, statement)
    moved = move_legacy_tables(connection, alias)
    issue = read_issue(connection, alias)
    rows = judge_issue(issue, ruleset)
    _stage(connection, rows, now)
    _transaction(connection, store_statements(alias))
    counts = Counter(
        zip(
            rows.columns["model"].tolist(),
            (level or "not judged" for level in rows.columns["level"].tolist()),
            strict=True,
        )
    )
    return Written(
        moved=moved,
        cities=issue.cities,
        hours=issue.hours,
        by_model_level=dict(sorted(counts.items())),
        wbgt_not_converged=rows.wbgt_not_converged,
        latest_issue=rows.columns["issued_at"]
        .max()
        .astype("datetime64[us]")
        .item()
        .replace(tzinfo=UTC),
    )


def store_issue_verdicts(context: AssetExecutionContext) -> None:
    """The step of an `open_meteo_live` run that judges the issue: the asset's body.

    One issue of every city is about 203 cities x 168 hours, judged four ways: 136,416 rows, which
    take about 2 seconds and, measured on a Mac at that size (2026-12-05, a synthetic lake on
    disk), about 260 MiB of resident memory over the process's imports, a third of it in DuckLake's
    writes. The Pod's own peak is in the log (`memory peak of the run's container`).
    """
    connection = attach_lake()
    try:
        connection.execute(f"SET threads = {DUCKDB_THREADS}")
        written = compute_and_store(connection, load_rules(), datetime.now(UTC))
    finally:
        connection.close()
    if written.moved is not None:
        for table, count in written.moved.items():
            context.log.info(f"moved {count} rows from {LEGACY_VERDICT_SCHEMA} into gold.{table}")
    total = sum(written.by_model_level.values())
    context.add_output_metadata(
        {"rows": total, "watermark": MetadataValue.timestamp(written.latest_issue)}
    )
    context.log.info(
        f"judged {written.hours} hours of {written.cities} cities, {total} verdicts stored"
    )
    for (model, level), count in written.by_model_level.items():
        context.log.info(f"model {model}, {level}: {count} verdicts")
    context.log.info(f"wbgt_not_converged: {written.wbgt_not_converged} hours")
    log_memory_peak(context)
