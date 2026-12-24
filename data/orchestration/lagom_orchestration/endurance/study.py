"""The endurance study: what a year of hours says about each city (ADR-0057, ADR-0065).

Each run judges every city's last 365 days of `gold.fct_conditions_hourly` with the rule
engine and replaces two tables of gold:

- `endurance_study_profile`, one row for each (city, sport, local month, local hour): how many
  hours each model approved, how many model B restricted, and by which cause.
- `endurance_study_reduction`, one row for each (city, number of components): how often model C,
  the running hours rebuilt from that many principal components and judged by B's rules, gives
  B's own level. The row with 0 components is model A, the baseline.

**Whole, every time.** Nothing is carried from one run to the next: the tables are replaced in
one transaction, so a rerun gives the same rows and a failure leaves the old ones.

**Model C.** Principal component analysis (PCA) finds the directions in which the variables vary
together, in order of how much variance each holds. Keeping the first k and projecting back
gives every variable again, with what the other directions held lost. The directions are fitted
on the hours outside TEST_MONTHS and tested on the hours inside them, so C is never judged on
hours it was fitted to. The skewed variables go through log(1 + x) first, and all are
standardised, so a unit does not decide a direction.

**Memory.** The year is read once from the lake into a local table that spills to disk, then
judged one city at a time. Only the test hours are held for all cities.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import duckdb
import numpy as np
from dagster import AssetExecutionContext, AssetKey, MaterializeResult, MetadataValue
from numpy.typing import NDArray

from lagom_orchestration.endurance.rules import (
    CAUTION,
    FAVOURABLE,
    NOT_JUDGED,
    SPORTS,
    UNFAVOURABLE,
    VARIABLE_INPUTS,
    RuleSet,
    judge,
    load_rules,
)
from lagom_orchestration.lake import _execute, _identifier, attach_lake
from lagom_orchestration.memory import log_memory_peak

STUDY_SCHEMA = "gold"
PROFILE_TABLE = "endurance_study_profile"
REDUCTION_TABLE = "endurance_study_reduction"
# One asset for each table: dagster-dbt needs a key of its own for each source a model reads.
STUDY_ASSETS = (
    AssetKey(["endurance", "study_profile"]),
    AssetKey(["endurance", "study_reduction"]),
)
STUDY_DAYS = 365
# A month of the northern spring, summer and autumn (the southern autumn, winter and spring).
TEST_MONTHS = (3, 7, 11)
REDUCTION_SPORT = "running"

# What restricts an hour, in the words the pages use, by the variable of the rule.
CAUSES = {
    "wbgt_c": "heat",
    "us_aqi": "air",
    "uv_index": "sun",
    "wind_speed_kmh": "wind",
    "wind_gusts_kmh": "wind",
    "precipitation_mm": "rain",
    "wind_chill_c": "cold",
}
CAUSE_NAMES = tuple(dict.fromkeys(CAUSES.values()))

INPUTS = tuple(sorted(set().union(*VARIABLE_INPUTS.values())))
# Inputs that vary around a middle. The rest are zero or more with a long tail.
SYMMETRIC = ("relative_humidity_pct", "surface_pressure_hpa", "temperature_c")

PROFILE_COUNTS = (
    "hours",
    "unjudged_hours",
    "a_favourable",
    "b_favourable",
    "b_caution",
    "b_unfavourable",
    "a_favourable_b_caution",
    "a_favourable_b_unfavourable",
    *(f"{cause}_hours" for cause in CAUSE_NAMES),
)
PROFILE_COLUMNS = {
    "city_id": "VARCHAR",
    "sport": "VARCHAR",
    "local_month": "INTEGER",
    "local_hour": "INTEGER",
    **dict.fromkeys(PROFILE_COUNTS, "BIGINT"),
}
REDUCTION_COLUMNS = {
    "city_id": "VARCHAR",
    "components": "INTEGER",
    "variance_kept": "DOUBLE",
    "hours": "BIGINT",
    "same_level": "BIGINT",
    "approved": "BIGINT",
    "approved_b_restricted": "BIGINT",
}
# On every row of both tables: the year read, the rules applied, when it was computed.
STAMP_COLUMNS = {
    "window_from": "TIMESTAMPTZ",
    "window_to": "TIMESTAMPTZ",
    "rule_version": "VARCHAR",
    "computed_at": "TIMESTAMPTZ",
}


class StudyError(RuntimeError):
    """The year cannot be studied, and the message says why."""


@dataclass(frozen=True)
class Fit:
    """The principal components: how to standardise the inputs, and the directions."""

    mean: NDArray[np.float64]
    scale: NDArray[np.float64]
    directions: NDArray[np.float64]
    variance_kept: NDArray[np.float64]


@dataclass(frozen=True)
class Written:
    cities: int
    hours: int
    profile_rows: int
    reduction_rows: int
    window_to: datetime


def _staging_query(alias: str) -> str:
    """The last STUDY_DAYS of the table, with each hour's local month and hour."""
    lake = _identifier(alias)
    inputs = ", ".join(f"h.{name}::DOUBLE AS {name}" for name in INPUTS)
    return f"""
        CREATE OR REPLACE TEMP TABLE study_hours AS
        SELECT h.city_id, h.valid_at, {inputs},
               c.latitude::DOUBLE AS latitude, c.longitude::DOUBLE AS longitude,
               c.acsm_heat_region::DOUBLE AS acsm_heat_region,
               month(timezone(c.timezone, h.valid_at))::INTEGER AS local_month,
               hour(timezone(c.timezone, h.valid_at))::INTEGER AS local_hour
        FROM {lake}.gold.fct_conditions_hourly AS h
        JOIN {lake}.gold.dim_endurance_city AS c ON h.city_id = c.city_id
        WHERE h.valid_at > (
            SELECT max(valid_at) - INTERVAL {STUDY_DAYS} DAY
            FROM {lake}.gold.fct_conditions_hourly
        )
    """


def _city_frames(
    connection: duckdb.DuckDBPyConnection,
) -> Iterator[tuple[str, dict[str, NDArray[Any]]]]:
    """Each city's hours in order, as the columns the engine judges."""
    cities = connection.execute("SELECT DISTINCT city_id FROM study_hours ORDER BY 1").fetchall()
    for (city,) in cities:
        fetched = connection.execute(
            "SELECT * EXCLUDE (city_id, valid_at), timezone('UTC', valid_at) AS valid_at "
            "FROM study_hours WHERE city_id = ? ORDER BY valid_at",
            [city],
        ).fetchnumpy()
        count = len(fetched["valid_at"])
        frame: dict[str, NDArray[Any]] = {
            "city_id": np.full(count, city, dtype=object),
            "valid_at": np.asarray(fetched["valid_at"]),
            "local_month": np.asarray(fetched["local_month"]),
            "local_hour": np.asarray(fetched["local_hour"]),
        }
        for name in (*INPUTS, "latitude", "longitude", "acsm_heat_region"):
            frame[name] = np.ma.filled(np.ma.asarray(fetched[name]).astype(float), np.nan)
        yield city, frame


def rule_causes(ruleset: RuleSet) -> dict[str, str]:
    """Each rule's cause. A rule over a variable with no cause is an error, not an 'other'."""
    unknown = sorted({rule.variable for rule in ruleset.rules} - set(CAUSES))
    if unknown:
        raise StudyError(f"the rule set has variables with no cause in CAUSES: {unknown}")
    return {rule.rule_id: CAUSES[rule.variable] for rule in ruleset.rules}


def profile_city(
    city: str, frame: dict[str, NDArray[Any]], ruleset: RuleSet
) -> tuple[list[tuple[Any, ...]], NDArray[np.int8], NDArray[np.int8]]:
    """The city's profile rows, and the levels models A and B gave REDUCTION_SPORT."""
    causes = rule_causes(ruleset)
    models = {model: judge(frame, ruleset, model).verdicts for model in ("A", "B")}
    slot = (frame["local_month"] - 1) * 24 + frame["local_hour"]
    rows: list[tuple[Any, ...]] = []
    for sport in SPORTS:
        a, b = models["A"][sport].level, models["B"][sport].level
        judged = (a != NOT_JUDGED) & (b != NOT_JUDGED)
        restricted_by = [
            {causes[rule] for rule in rules} for rules in models["B"][sport].deciding_rules
        ]
        flags = {
            "hours": judged,
            "unjudged_hours": ~judged,
            "a_favourable": judged & (a == FAVOURABLE),
            "b_favourable": judged & (b == FAVOURABLE),
            "b_caution": judged & (b == CAUTION),
            "b_unfavourable": judged & (b == UNFAVOURABLE),
            "a_favourable_b_caution": judged & (a == FAVOURABLE) & (b == CAUTION),
            "a_favourable_b_unfavourable": judged & (a == FAVOURABLE) & (b == UNFAVOURABLE),
            **{
                f"{cause}_hours": judged & np.array([cause in by for by in restricted_by])
                for cause in CAUSE_NAMES
            },
        }
        counts = [np.bincount(slot[flags[name]], minlength=12 * 24) for name in PROFILE_COUNTS]
        for index in np.flatnonzero(np.bincount(slot, minlength=12 * 24)):
            month, hour = divmod(int(index), 24)
            rows.append((city, sport, month + 1, hour, *(int(c[index]) for c in counts)))
    levels = models["A"][REDUCTION_SPORT].level, models["B"][REDUCTION_SPORT].level
    return rows, levels[0], levels[1]


def _to_matrix(frame: dict[str, NDArray[Any]]) -> NDArray[np.float64]:
    return np.column_stack(
        [
            frame[name] if name in SYMMETRIC else np.log1p(np.clip(frame[name], 0, None))
            for name in INPUTS
        ]
    )


def _from_matrix(matrix: NDArray[np.float64]) -> dict[str, NDArray[np.float64]]:
    """The inputs again, in their own units and inside their physical range."""
    columns = {
        name: matrix[:, index]
        if name in SYMMETRIC
        else np.clip(np.expm1(matrix[:, index]), 0, None)
        for index, name in enumerate(INPUTS)
    }
    columns["relative_humidity_pct"] = np.clip(columns["relative_humidity_pct"], 0, 100)
    return columns


class Moments:
    """The sums a covariance needs, added one city at a time."""

    def __init__(self) -> None:
        size = len(INPUTS)
        self.count = 0
        self.total = np.zeros(size)
        self.products = np.zeros((size, size))

    def add(self, matrix: NDArray[np.float64]) -> None:
        self.count += len(matrix)
        self.total += matrix.sum(axis=0)
        self.products += matrix.T @ matrix

    def fit(self) -> Fit:
        if self.count < 2:
            raise StudyError("no complete hour outside the test months: nothing to fit")
        mean = self.total / self.count
        covariance = self.products / self.count - np.outer(mean, mean)
        scale = np.sqrt(np.clip(np.diag(covariance), 0, None))
        constant = [name for name, value in zip(INPUTS, scale, strict=True) if not value > 1e-6]
        if constant:
            raise StudyError(f"inputs that never vary cannot be standardised: {constant}")
        values, vectors = np.linalg.eigh(covariance / np.outer(scale, scale))
        order = np.argsort(values)[::-1]
        # A variance is never negative. An eigenvalue just below zero is rounding, and would make
        # the share kept pass 1 and fall back.
        kept = np.cumsum(np.clip(values[order], 0, None))
        return Fit(mean, scale, vectors[:, order], kept / kept[-1])


def reduction_rows(
    city: str,
    frame: dict[str, NDArray[Any]],
    level_a: NDArray[np.int8],
    level_b: NDArray[np.int8],
    fit: Fit,
    ruleset: RuleSet,
) -> list[tuple[Any, ...]]:
    """Model A, then C with 1 to all components, against B over the city's test hours."""

    def row(components: int, variance: float | None, level: NDArray[np.int8]) -> tuple[Any, ...]:
        both = (level != NOT_JUDGED) & (level_b != NOT_JUDGED)
        approved = both & (level == FAVOURABLE)
        return (
            city,
            components,
            variance,
            int(both.sum()),
            int((both & (level == level_b)).sum()),
            int(approved.sum()),
            int((approved & (level_b != FAVOURABLE)).sum()),
        )

    rows = [row(0, None, level_a)]
    scores = ((_to_matrix(frame) - fit.mean) / fit.scale) @ fit.directions
    for k in range(1, len(INPUTS) + 1):
        rebuilt = (scores[:, :k] @ fit.directions[:, :k].T) * fit.scale + fit.mean
        verdict = judge({**frame, **_from_matrix(rebuilt)}, ruleset, "B").verdicts
        rows.append(row(k, float(fit.variance_kept[k - 1]), verdict[REDUCTION_SPORT].level))
    return rows


def _replace(
    connection: duckdb.DuckDBPyConnection,
    table: str,
    columns: dict[str, str],
    rows: list[tuple[Any, ...]],
    stamp: tuple[Any, ...],
) -> None:
    """Replace `table` with `rows`, each with the run's stamp. Runs inside a transaction."""
    typed = {**columns, **STAMP_COLUMNS}
    body = ", ".join(f"{_identifier(name)} {kind}" for name, kind in typed.items())
    connection.execute(f"CREATE OR REPLACE TEMP TABLE study_rows ({body})")
    arrays = {
        name: np.ma.masked_invalid(np.array(values, dtype=float))
        if columns[name] == "DOUBLE"
        else np.array(values, dtype=object if columns[name] == "VARCHAR" else np.int64)
        for name, values in zip(columns, zip(*rows, strict=True), strict=True)
    }
    connection.register("study_arrays", arrays)
    placeholders = ", ".join("?" for _ in stamp)
    connection.execute(f"INSERT INTO study_rows SELECT *, {placeholders} FROM study_arrays", stamp)
    connection.unregister("study_arrays")
    _execute(connection, f"CREATE OR REPLACE TABLE {table} AS SELECT * FROM study_rows")


def compute_and_store(
    connection: duckdb.DuckDBPyConnection,
    ruleset: RuleSet,
    computed_at: datetime,
    alias: str = "lake",
) -> Written:
    """Study the year and replace both tables, together."""
    _execute(connection, _staging_query(alias))
    window = connection.execute(
        "SELECT count(*), min(valid_at), max(valid_at) FROM study_hours"
    ).fetchone()
    if window is None or window[0] == 0:
        raise StudyError("gold.fct_conditions_hourly has no rows: there is no year to study")
    profile: list[tuple[Any, ...]] = []
    tests: list[tuple[str, dict[str, NDArray[Any]], NDArray[np.int8], NDArray[np.int8]]] = []
    moments = Moments()
    for city, frame in _city_frames(connection):
        rows, level_a, level_b = profile_city(city, frame, ruleset)
        profile.extend(rows)
        matrix = _to_matrix(frame)
        complete = ~np.isnan(matrix).any(axis=1)
        test = complete & np.isin(frame["local_month"], TEST_MONTHS)
        moments.add(matrix[complete & ~test])
        if test.any():
            kept = {name: values[test] for name, values in frame.items()}
            tests.append((city, kept, level_a[test], level_b[test]))
    fit = moments.fit()
    reduction = [row for test_ in tests for row in reduction_rows(*test_, fit, ruleset)]
    if not reduction:
        raise StudyError(f"no complete hour in the test months {TEST_MONTHS}")

    stamp = (window[1], window[2], ruleset.version, computed_at)
    schema = f"{_identifier(alias)}.{_identifier(STUDY_SCHEMA)}"
    connection.execute("BEGIN TRANSACTION")
    try:
        _replace(connection, f"{schema}.{PROFILE_TABLE}", PROFILE_COLUMNS, profile, stamp)
        _replace(connection, f"{schema}.{REDUCTION_TABLE}", REDUCTION_COLUMNS, reduction, stamp)
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise
    return Written(
        cities=len({row[0] for row in profile}),
        hours=int(window[0]),
        profile_rows=len(profile),
        reduction_rows=len(reduction),
        window_to=window[2],
    )


def store_study(context: AssetExecutionContext) -> Iterator[MaterializeResult[None]]:
    """The Dagster step: study the lake's last year, store it, log what it cost."""
    connection = attach_lake()
    try:
        written = compute_and_store(connection, load_rules(), datetime.now(UTC))
    finally:
        connection.close()
    context.log.info(
        f"studied {written.hours} hours of {written.cities} cities up to {written.window_to}: "
        f"{written.profile_rows} profile rows, {written.reduction_rows} reduction rows"
    )
    log_memory_peak(context)
    counts = (written.profile_rows, written.reduction_rows)
    for key, rows in zip(STUDY_ASSETS, counts, strict=True):
        watermark = MetadataValue.timestamp(written.window_to)
        yield MaterializeResult(asset_key=key, metadata={"rows": rows, "watermark": watermark})
