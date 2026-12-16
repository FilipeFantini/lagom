"""The stored verdicts of a forecast issue, on a DuckLake on disk (ADR-0058, decision 9).

The gold and silver tables the step reads are made here with synthetic cities and hours, small
enough to read: two cities, a forecast of 30 hours, and an air quality that is clean unless a
test says otherwise. Rain tells the issues apart: each issue of a test has its own rainfall,
which the rain rule turns into its own level, so a stored row says which issue it came from by
its level as well as by its `issued_at`.
"""

import csv
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

import duckdb
import numpy as np
import pytest

from lagom_orchestration import verdicts
from lagom_orchestration.endurance.rules import (
    MODELS,
    RULES_PATH,
    SPORTS,
    VARIABLE_INPUTS,
    judge,
    load_rules,
)
from lagom_orchestration.lake import (
    Deleted,
    attach_lake,
    delete_expired_verdicts,
    retain_and_compact,
    verdict_table_exists,
)
from lagom_orchestration.verdicts import (
    HOURLY_COLUMNS,
    INPUT_COLUMNS,
    KEPT_COLUMNS,
    LOOKBACK_HOURS,
    VARIABLE_COLUMNS,
    VerdictError,
    compute_and_store,
    read_issue,
    store_issue_verdicts,
)

RULESET = load_rules()
HOURS = 30  # of each issue's forecast
CITIES = {
    # city_id: (latitude, longitude, ACSM heat region)
    "madrid": (40.4, -3.7, 2),
    "delhi": (28.6, 77.2, 3),
}
POLLUTANTS = sorted(VARIABLE_INPUTS["us_aqi"])
# The rain of an issue and the level the rain rule gives it: none, above 2.5, above 7.6 mm.
RAIN_LEVEL = {0.0: "favourable", 3.0: "caution", 8.0: "unfavourable"}
FAVOURABLE_RAIN, CAUTION_RAIN, UNFAVOURABLE_RAIN = 0.0, 3.0, 8.0


@pytest.fixture
def lake(tmp_path, monkeypatch):  # type: ignore[no-untyped-def]
    """The environment of a run, pointing at a DuckLake on disk (the R2 secret is unused)."""
    for name, value in {
        "HOME": str(tmp_path),  # DuckDB installs its extensions under HOME
        "LAGOM_LAKE_CATALOG": f"ducklake:{tmp_path / 'catalog.ducklake'}",
        "LAGOM_LAKE_DATA_PATH": f"{tmp_path / 'data'}/",
        "LAGOM_LAKE_METADATA_SCHEMA": "main",
        "LAGOM_R2_ACCESS_KEY_ID": "test",
        "LAGOM_R2_SECRET_ACCESS_KEY": "test",
        "LAGOM_R2_ENDPOINT": "https://test.invalid",
    }.items():
        monkeypatch.setenv(name, value)
    connection = attach_lake()
    for schema in ("bronze", "gold", "silver"):
        connection.execute(f"CREATE SCHEMA lake.{schema}")
    yield connection
    connection.close()


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def weather(city: str, valid_at: datetime, rain: float) -> dict[str, float]:
    """One hour of a city: a cool day that varies with the hour and the city, so that every
    variable has values of its own. Nothing here reaches a limit, but the rain."""
    hour = valid_at.hour + valid_at.minute / 60
    sun = max(0.0, float(np.sin((hour - 6) / 12 * np.pi)))
    shift = list(CITIES).index(city)
    return {
        "temperature_c": 3.0 + 6.0 * sun + 2.0 * shift,
        "relative_humidity_pct": 70.0 - 20.0 * sun,
        "surface_pressure_hpa": 1000.0 + shift,
        "wind_speed_kmh": 5.0 + 6.0 * sun,
        "wind_gusts_kmh": 9.0 + 8.0 * sun,
        "precipitation_mm": rain,
        "uv_index": 4.0 * sun,
        # No radiation: the sun's angle at each city's longitude is the engine's to compute
        # (tests/test_endurance_indices.py), and a made-up radiation at the wrong angle would
        # give a heat verdict of its own.
        "shortwave_radiation_wm2": 0.0,
        "direct_radiation_wm2": 0.0,
    }


def air(city: str, valid_at: datetime, pm: float = 5.0) -> dict[str, float]:
    return {
        "pm2_5_ugm3": pm,
        "pm10_ugm3": pm * 2,
        "ozone_ugm3": 60.0,
        "nitrogen_dioxide_ugm3": 10.0,
        "sulphur_dioxide_ugm3": 3.0,
        "carbon_monoxide_ugm3": 200.0,
    }


def hours_after(issued_at: datetime, count: int) -> list[datetime]:
    """The hours of a forecast issued at `issued_at`: from the first full hour after it."""
    first = issued_at.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return [first + timedelta(hours=n) for n in range(count)]


def build_gold(
    connection: Any,
    issued_at: datetime,
    rain: float,
    *,
    lookback_pm: float | None = 5.0,
    count: int = HOURS,
    cities: dict[str, tuple[float, float, int]] = CITIES,
) -> None:
    """Replace the gold forecast, the city dimension and silver's air quality, as a run's dbt
    would: the forecast holds one issue, and silver the air quality of the hours around it.
    `lookback_pm` is the PM2.5 of the hours before the issue; None leaves them out."""
    columns = {name: "DOUBLE" for name in INPUT_COLUMNS}
    connection.execute("DROP TABLE IF EXISTS lake.gold.fct_forecast_hourly")
    connection.execute("DROP TABLE IF EXISTS lake.gold.dim_endurance_city")
    connection.execute("DROP VIEW IF EXISTS lake.silver.stg_open_meteo__air_quality")
    connection.execute("DROP TABLE IF EXISTS lake.bronze.open_meteo_air_quality")
    connection.execute(
        "CREATE TABLE lake.gold.fct_forecast_hourly (city_id VARCHAR, valid_at TIMESTAMPTZ, "
        f"issued_at TIMESTAMPTZ, {', '.join(f'{n} {t}' for n, t in columns.items())})"
    )
    connection.execute(
        "CREATE TABLE lake.gold.dim_endurance_city "
        "(city_id VARCHAR, latitude DOUBLE, longitude DOUBLE, acsm_heat_region INTEGER)"
    )
    # Silver is a view over bronze, as dbt builds it for Open-Meteo.
    connection.execute(
        "CREATE TABLE lake.bronze.open_meteo_air_quality (city_id VARCHAR, "
        f"valid_at TIMESTAMPTZ, {', '.join(f'{n} DOUBLE' for n in POLLUTANTS)})"
    )
    connection.execute(
        "CREATE VIEW lake.silver.stg_open_meteo__air_quality AS "
        "SELECT * FROM lake.bronze.open_meteo_air_quality"
    )
    forecast: list[list[Any]] = []
    silver: list[list[Any]] = []
    for city, (latitude, longitude, region) in cities.items():
        connection.execute(
            "INSERT INTO lake.gold.dim_endurance_city VALUES (?, ?, ?, ?)",
            [city, latitude, longitude, region],
        )
        for valid_at in hours_after(issued_at, count):
            row = {**weather(city, valid_at, rain), **air(city, valid_at)}
            forecast.append([city, valid_at, issued_at, *(row[name] for name in INPUT_COLUMNS)])
        if lookback_pm is None:
            continue
        # The 25 hours up to the issue's own are in silver: the step must take only the 12.
        first = hours_after(issued_at, 1)[0] - timedelta(hours=25)
        for n in range(25):
            valid_at = first + timedelta(hours=n)
            row = air(city, valid_at, lookback_pm)
            silver.append([city, valid_at, *(row[name] for name in POLLUTANTS)])
    insert_rows(connection, "lake.gold.fct_forecast_hourly", forecast)
    insert_rows(connection, "lake.bronze.open_meteo_air_quality", silver)


def insert_rows(connection: Any, table: str, rows: list[list[Any]]) -> None:
    """One insert for all the rows, which a DuckLake commits once (a row at a time makes a
    snapshot for each)."""
    if not rows:
        return
    values = ", ".join("(" + ", ".join("?" * len(rows[0])) + ")" for _ in rows)
    connection.execute(f"INSERT INTO {table} VALUES {values}", [v for row in rows for v in row])


def store(connection: Any, now: str = "2026-12-05T12:00") -> verdicts.Written:
    return compute_and_store(connection, RULESET, utc(now))


def rows(connection: Any, table: str, order: str, columns: str = "*") -> list[tuple[Any, ...]]:
    return connection.execute(
        f"SELECT {columns} FROM lake.gold.{table} ORDER BY {order}"
    ).fetchall()


def hourly(connection: Any, columns: str = "*") -> list[tuple[Any, ...]]:
    return rows(
        connection,
        "endurance_verdict_by_issue",
        "city_id, issued_at, valid_at, model, sport",
        columns,
    )


def kept(connection: Any, columns: str = "*") -> list[tuple[Any, ...]]:
    return rows(
        connection, "endurance_verdict_kept", "city_id, valid_at, model, sport, horizon", columns
    )


WITHOUT_CLOCK = ", ".join(n for n, _ in HOURLY_COLUMNS if n != "computed_at")
KEPT_WITHOUT_CLOCK = ", ".join(n for n, _ in KEPT_COLUMNS if n != "computed_at")


# ------------------------------------------------------------------ the tables' columns


def seed_variables() -> set[str]:
    with RULES_PATH.open(newline="") as seed:
        return {row["variable"] for row in csv.DictReader(seed)}


def test_the_tables_have_a_column_for_each_variable_of_the_seed() -> None:
    """A variable added to the seed must get a column, or its values would be dropped silently."""
    assert seed_variables() == set(VARIABLE_COLUMNS)
    assert {rule.variable for rule in RULESET.rules} == set(VARIABLE_COLUMNS)
    # The engine computes no variable the tables lack: the seed may use only these.
    assert set(VARIABLE_INPUTS) == set(VARIABLE_COLUMNS)


def test_the_created_tables_have_explicit_types_and_the_seeds_variables(lake) -> None:  # type: ignore[no-untyped-def]
    for statement in verdicts.table_statements():
        lake.execute(statement)
    for statement in verdicts.table_statements():  # creating them twice is a no-op
        lake.execute(statement)

    def columns(table: str) -> list[tuple[str, str]]:
        return lake.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_catalog = 'lake' AND table_schema = 'gold' AND table_name = ? "
            "ORDER BY ordinal_position",
            [table],
        ).fetchall()

    hourly_columns, kept_columns = (
        columns("endurance_verdict_by_issue"),
        columns("endurance_verdict_kept"),
    )
    assert hourly_columns == [
        ("city_id", "VARCHAR"),
        ("issued_at", "TIMESTAMP WITH TIME ZONE"),
        ("valid_at", "TIMESTAMP WITH TIME ZONE"),
        ("model", "VARCHAR"),
        ("sport", "VARCHAR"),
        ("level", "VARCHAR"),
        ("deciding_rules", "VARCHAR[]"),
        ("unjudged_rules", "VARCHAR[]"),
        ("rule_version", "VARCHAR"),
        *((name, "DOUBLE") for name in VARIABLE_COLUMNS),
        ("computed_at", "TIMESTAMP WITH TIME ZONE"),
    ]
    assert kept_columns == [*hourly_columns, ("horizon", "VARCHAR")]
    # What the seed says is a variable is exactly what the tables hold as doubles.
    assert {name for name, kind in hourly_columns if kind == "DOUBLE"} == seed_variables()
    assert {name for name, kind in kept_columns if kind == "DOUBLE"} == seed_variables()


def test_the_step_reads_the_columns_the_gold_model_has() -> None:
    """Every input the rules name is a column of fct_forecast_hourly, which the test's tables
    only imitate."""
    sql = (RULES_PATH.parents[1] / "models/marts/endurance/fct_forecast_hourly.sql").read_text()
    missing = [name for name in INPUT_COLUMNS if f"{name}," not in sql]
    assert missing == []


# ----------------------------------------------------------------- what is stored for an issue

ISSUE = utc("2026-12-02T10:20")


def test_an_issue_is_stored_for_both_models_and_sports_and_only_for_its_own_hours(lake) -> None:  # type: ignore[no-untyped-def]
    build_gold(lake, ISSUE, FAVOURABLE_RAIN)
    written = store(lake)

    stored = hourly(lake)
    assert len(stored) == len(CITIES) * HOURS * len(MODELS) * len(SPORTS)
    assert written.cities == 2 and written.hours == 2 * HOURS
    # None of the lookback's hours (before the issue) is stored; the first hour is 11:00.
    assert min(valid for _, _, valid, *_ in stored) == utc("2026-12-02T11:00")
    assert {row[1] for row in stored} == {ISSUE}
    assert {(row[3], row[4]) for row in stored} == {(m, s) for m in MODELS for s in SPORTS}
    assert {row[8] for row in stored} == {RULESET.version}
    # Every hour is judged: each rule has its inputs, the AQI thanks to the lookback.
    assert {row[5] for row in stored} == {"favourable"}
    assert sum(written.by_model_level.values()) == len(stored)
    assert written.by_model_level[("A", "favourable")] == len(stored) // 2
    assert written.wbgt_not_converged == 0


def test_the_variables_of_model_a_are_its_rules_and_the_rest_are_null(lake) -> None:  # type: ignore[no-untyped-def]
    build_gold(lake, ISSUE, CAUTION_RAIN)
    store(lake)
    names = ", ".join(VARIABLE_COLUMNS)
    by_model: dict[str, set[tuple[bool, ...]]] = {"A": set(), "B": set()}
    for model, *values in lake.execute(
        f"SELECT model, {names} FROM lake.gold.endurance_verdict_by_issue"
    ).fetchall():
        by_model[model].add(tuple(value is not None for value in values))

    present_a = {rule.variable for rule in RULESET.for_model("A")}
    assert present_a == {"wind_chill_c", "precipitation_mm", "wind_speed_kmh", "wind_gusts_kmh"}
    assert by_model["A"] == {tuple(name in present_a for name in VARIABLE_COLUMNS)}
    assert by_model["B"] == {tuple(True for _ in VARIABLE_COLUMNS)}


def test_a_rerun_of_the_same_issue_gives_the_same_rows(lake) -> None:  # type: ignore[no-untyped-def]
    build_gold(lake, ISSUE, CAUTION_RAIN)
    store(lake, now="2026-12-02T10:30")
    first = hourly(lake, WITHOUT_CLOCK), kept(lake, KEPT_WITHOUT_CLOCK)
    store(lake, now="2026-12-02T11:00")
    second = hourly(lake, WITHOUT_CLOCK), kept(lake, KEPT_WITHOUT_CLOCK)

    assert first == second
    per_hour = len(CITIES) * len(MODELS) * len(SPORTS)
    assert len(first[0]) == HOURS * per_hour
    # final for every hour; day_before only for the hours at or after the issue + 24 h:
    # 11:00 to 16:00 on the 3rd, the issue being 10:20 on the 2nd and the forecast 30 hours.
    horizons = [
        h
        for (h,) in lake.execute("SELECT horizon FROM lake.gold.endurance_verdict_kept").fetchall()
    ]
    assert (horizons.count("final"), horizons.count("day_before")) == (
        HOURS * per_hour,
        6 * per_hour,
    )
    # The clock is the one thing that changed, in both tables.
    for table in ("endurance_verdict_by_issue", "endurance_verdict_kept"):
        stamps = lake.execute(f"SELECT DISTINCT computed_at FROM lake.gold.{table}").fetchall()
        assert stamps == [(utc("2026-12-02T11:00"),)]


def test_the_lookback_hours_are_judged_but_not_stored(lake) -> None:  # type: ignore[no-untyped-def]
    """The first hours of an issue need the hours before it. Without them the AQI of the first
    hour has no window and the hour is not judged; with a polluted lookback it is a number, and
    unfavourable by the air alone. Either way, no hour before the issue is stored."""
    first_hour = utc("2026-12-02T11:00")
    select = "model, valid_at, level, unjudged_rules, us_aqi"

    build_gold(lake, ISSUE, FAVOURABLE_RAIN, lookback_pm=None)
    store(lake)
    without = [r for r in hourly(lake, select) if r[0] == "B" and r[1] == first_hour]
    build_gold(lake, ISSUE, FAVOURABLE_RAIN, lookback_pm=200.0)
    store(lake)
    polluted = hourly(lake, select)
    polluted_b = [r for r in polluted if r[0] == "B" and r[1] == first_hour]

    assert {(r[2], tuple(r[3]), r[4]) for r in without} == {(None, ("air_us_aqi",), None)}
    # 200 ug/m3 of PM2.5 over the 11 hours before drags the NowCast of an hour of 5 well above
    # 150 (a weight of 0.5 a step: about 100 ug/m3, AQI 174).
    assert {r[2] for r in polluted_b} == {"unfavourable"}
    assert all(r[4] is not None and 150 < r[4] < 200 for r in polluted_b)
    # Silver holds 25 hours before the first one, and none of them was stored.
    assert min(r[1] for r in polluted) == first_hour
    # Model A reads no air, so it is the same with or without the lookback.
    assert {r[2] for r in polluted if r[0] == "A" and r[1] == first_hour} == {"favourable"}


def test_only_the_12_hours_before_the_issue_are_read_as_lookback(lake) -> None:  # type: ignore[no-untyped-def]
    build_gold(lake, ISSUE, FAVOURABLE_RAIN, count=3)
    issue = read_issue(lake)

    lookback_hours = sorted(
        {
            valid
            for valid, back in zip(issue.columns["valid_at"], issue.lookback, strict=True)
            if back
        }
    )
    assert lookback_hours[0] == np.datetime64("2026-12-01T23:00")
    assert lookback_hours[-1] == np.datetime64("2026-12-02T10:00")
    assert len(lookback_hours) == LOOKBACK_HOURS
    # Two cities, 3 forecast hours and 12 lookback hours each.
    assert len(issue.lookback) == 2 * (3 + LOOKBACK_HOURS) and issue.hours == 6


def test_the_frame_of_one_city_judged_directly_gives_the_stored_verdicts(lake) -> None:  # type: ignore[no-untyped-def]
    """The frame the step reads for a city is what the engine documents, and judging it alone
    gives what is stored for that city, which the step judged with the other city beside it."""
    build_gold(lake, ISSUE, UNFAVOURABLE_RAIN)
    store(lake)

    # The same city, by hand: 12 lookback hours with air only, then the forecast.
    city = "delhi"
    latitude, longitude, region = CITIES[city]
    lookback = [ISSUE.replace(minute=0) - timedelta(hours=n) for n in range(LOOKBACK_HOURS)][::-1]
    forecast = hours_after(ISSUE, HOURS)
    frame: dict[str, Any] = {
        "city_id": np.array([city] * (len(lookback) + len(forecast))),
        "valid_at": np.array(
            [np.datetime64(h.replace(tzinfo=None), "s") for h in lookback + forecast]
        ),
        "latitude": latitude,
        "longitude": longitude,
        "acsm_heat_region": region,
    }
    n = len(lookback) + len(forecast)
    for name in INPUT_COLUMNS:
        values = [None if name not in POLLUTANTS else air(city, h, 5.0)[name] for h in lookback] + [
            {**weather(city, h, UNFAVOURABLE_RAIN), **air(city, h)}[name] for h in forecast
        ]
        frame[name] = np.array(values, dtype=float)
    frame = {k: (np.broadcast_to(v, n).copy() if np.ndim(v) == 0 else v) for k, v in frame.items()}

    read = read_issue(lake)
    mine = (read.columns["city_id"] == city).tolist()
    for name, expected in frame.items():
        np.testing.assert_array_equal(np.asarray(read.columns[name])[mine], expected, err_msg=name)

    for model in MODELS:
        judgement = judge(frame, RULESET, model)
        for sport in SPORTS:
            verdict = judgement.verdicts[sport]
            expected_rows = list(
                zip(
                    verdict.level_names()[len(lookback) :],
                    [list(r) for r in verdict.deciding_rules[len(lookback) :]],
                    [list(r) for r in verdict.unjudged_rules[len(lookback) :]],
                    strict=True,
                )
            )
            stored = lake.execute(
                "SELECT level, deciding_rules, unjudged_rules "
                "FROM lake.gold.endurance_verdict_by_issue "
                "WHERE city_id = ? AND model = ? AND sport = ? ORDER BY valid_at",
                [city, model, sport],
            ).fetchall()
            assert stored == [tuple(row) for row in expected_rows], (model, sport)


def test_an_empty_forecast_fails_loudly_and_writes_nothing(lake) -> None:  # type: ignore[no-untyped-def]
    build_gold(lake, ISSUE, FAVOURABLE_RAIN, cities={})
    with pytest.raises(VerdictError, match="no issue to judge"):
        store(lake)
    assert verdict_table_exists(lake)
    assert hourly(lake) == [] and kept(lake) == []


def test_a_city_without_a_heat_region_stops_the_step(lake) -> None:  # type: ignore[no-untyped-def]
    build_gold(lake, ISSUE, FAVOURABLE_RAIN)
    lake.execute("UPDATE lake.gold.dim_endurance_city SET acsm_heat_region = NULL")
    with pytest.raises(ValueError, match="acsm_heat_region"):
        store(lake)
    assert hourly(lake) == []


def test_a_failed_write_leaves_the_tables_as_they_were(lake, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """One transaction: the statements that ran before the failing one are rolled back."""
    build_gold(lake, ISSUE, FAVOURABLE_RAIN)
    store(lake)
    before = hourly(lake), kept(lake)
    later = utc("2026-12-02T12:20")
    build_gold(lake, later, CAUTION_RAIN)
    real = verdicts.store_statements
    monkeypatch.setattr(
        verdicts,
        "store_statements",
        lambda alias="lake": [*real(alias), "INSERT INTO lake.gold.no_such_table VALUES (1)"],
    )
    with pytest.raises(duckdb.Error, match="no_such_table"):
        store(lake)
    assert (hourly(lake), kept(lake)) == before


# ------------------------------------------------- the move out of the schema `endurance`


def as_legacy(connection: Any) -> None:
    """Put the stored verdicts where the step kept them before ADR-0064: `endurance`."""
    connection.execute("CREATE SCHEMA lake.endurance")
    for old, new, _ in verdicts.LEGACY_TABLES:
        connection.execute(f"CREATE TABLE lake.endurance.{old} AS SELECT * FROM lake.gold.{new}")
        connection.execute(f"DROP TABLE lake.gold.{new}")


def schemas(connection: Any) -> set[str]:
    return {
        name
        for (name,) in connection.execute(
            "SELECT schema_name FROM information_schema.schemata WHERE catalog_name = 'lake'"
        ).fetchall()
    }


def test_the_first_run_moves_the_legacy_verdicts_into_gold_and_drops_the_schema(lake) -> None:  # type: ignore[no-untyped-def]
    """Moved and then stored gives what storing both issues in gold gives (the clock apart)."""
    later = utc("2026-12-02T12:20")
    build_gold(lake, ISSUE, FAVOURABLE_RAIN)
    store(lake)
    build_gold(lake, later, CAUTION_RAIN)
    store(lake)
    expected = hourly(lake, WITHOUT_CLOCK), kept(lake, KEPT_WITHOUT_CLOCK)
    for _, new, _ in verdicts.LEGACY_TABLES:
        lake.execute(f"DROP TABLE lake.gold.{new}")

    build_gold(lake, ISSUE, FAVOURABLE_RAIN)
    store(lake)
    first = len(hourly(lake)), len(kept(lake))
    as_legacy(lake)
    build_gold(lake, later, CAUTION_RAIN)
    written = store(lake)

    assert written.moved == {
        "endurance_verdict_by_issue": first[0],
        "endurance_verdict_kept": first[1],
    }
    assert (hourly(lake, WITHOUT_CLOCK), kept(lake, KEPT_WITHOUT_CLOCK)) == expected
    assert "endurance" not in schemas(lake)
    assert store(lake).moved is None  # once moved, nothing is left to move


def test_with_no_legacy_schema_nothing_is_moved(lake) -> None:  # type: ignore[no-untyped-def]
    build_gold(lake, ISSUE, FAVOURABLE_RAIN)
    assert store(lake).moved is None


def test_only_one_legacy_table_stops_the_step_before_it_writes(lake) -> None:  # type: ignore[no-untyped-def]
    build_gold(lake, ISSUE, FAVOURABLE_RAIN)
    store(lake)
    as_legacy(lake)
    lake.execute("DROP TABLE lake.endurance.verdict_kept")
    with pytest.raises(VerdictError, match="only some of"):
        store(lake)
    assert hourly(lake) == []


def test_legacy_and_gold_rows_together_stop_the_step_and_move_nothing(lake) -> None:  # type: ignore[no-untyped-def]
    build_gold(lake, ISSUE, FAVOURABLE_RAIN)
    store(lake)
    as_legacy(lake)
    store(lake)  # moves them
    lake.execute("CREATE SCHEMA lake.endurance")
    for old, new, _ in verdicts.LEGACY_TABLES:
        lake.execute(f"CREATE TABLE lake.endurance.{old} AS SELECT * FROM lake.gold.{new}")
    before = hourly(lake), kept(lake)
    with pytest.raises(VerdictError, match="already has rows"):
        store(lake)
    assert (hourly(lake), kept(lake)) == before
    assert "endurance" in schemas(lake)


def test_a_failed_move_leaves_the_legacy_tables_and_an_empty_gold(lake, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    build_gold(lake, ISSUE, FAVOURABLE_RAIN)
    store(lake)
    legacy = hourly(lake), kept(lake)
    as_legacy(lake)
    real = verdicts._execute

    def fail_on_drop_schema(connection: Any, statement: str) -> Any:
        if statement.startswith("DROP SCHEMA"):
            raise duckdb.Error("injected failure")
        return real(connection, statement)

    monkeypatch.setattr(verdicts, "_execute", fail_on_drop_schema)
    with pytest.raises(duckdb.Error, match="injected failure"):
        store(lake)
    monkeypatch.undo()
    assert hourly(lake) == [] and kept(lake) == []
    orders = (
        "city_id, issued_at, valid_at, model, sport",
        "city_id, valid_at, model, sport, horizon",
    )
    still_legacy = tuple(
        lake.execute(f"SELECT * FROM lake.endurance.{old} ORDER BY {order}").fetchall()
        for (old, _, _), order in zip(verdicts.LEGACY_TABLES, orders, strict=True)
    )
    assert still_legacy == legacy


# --------------------------------------------------------------------- the kept verdicts

ISSUES = [
    (utc("2026-12-02T10:20"), FAVOURABLE_RAIN),
    (utc("2026-12-02T12:20"), CAUTION_RAIN),
    (utc("2026-12-03T08:20"), UNFAVOURABLE_RAIN),
]


def expected_kept(issues: list[tuple[datetime, float]]) -> dict[tuple[datetime, str], Any]:
    """Independent of the SQL: for each hour, the newest issue at or before the hour (final) or
    24 hours before it (day_before) among the issues whose forecast reaches the hour."""
    expected: dict[tuple[datetime, str], Any] = {}
    for issued_at, rain in issues:
        for valid_at in hours_after(issued_at, HOURS):
            for horizon, lead in (("final", 0), ("day_before", 24)):
                if issued_at + timedelta(hours=lead) <= valid_at:
                    key = (valid_at, horizon)
                    if key not in expected or expected[key][0] < issued_at:
                        expected[key] = (issued_at, rain)
    return expected


def kept_summary(connection: Any, model: str = "B", sport: str = "running") -> dict[Any, Any]:
    """The kept verdicts of one city, model and sport: {(hour, horizon): (issue, level)}."""
    found = connection.execute(
        "SELECT valid_at, horizon, issued_at, level FROM lake.gold.endurance_verdict_kept "
        "WHERE city_id = 'delhi' AND model = ? AND sport = ?",
        [model, sport],
    ).fetchall()
    return {(valid, horizon): (issued, level) for valid, horizon, issued, level in found}


def test_the_kept_verdicts_are_the_final_and_the_day_before_of_each_hour(lake) -> None:  # type: ignore[no-untyped-def]
    for issued_at, rain in ISSUES:
        build_gold(lake, issued_at, rain)
        store(lake)

    expected = expected_kept(ISSUES)
    for model in MODELS:
        for sport in SPORTS:
            summary = kept_summary(lake, model, sport)
            assert summary == {
                key: (issued, RAIN_LEVEL[rain]) for key, (issued, rain) in expected.items()
            }, (model, sport)
    # The rule, spelled out for the hours that tell it apart:
    summary = kept_summary(lake)
    issue1, issue2, issue3 = (issued for issued, _ in ISSUES)
    # 11:00 and 12:00 are before the second issue (12:20): they keep the first as their final.
    assert summary[(utc("2026-12-02T12:00"), "final")][0] == issue1
    # 13:00 on is in the second, and the next day's 09:00 in the third.
    assert summary[(utc("2026-12-02T13:00"), "final")][0] == issue2
    assert summary[(utc("2026-12-03T08:00"), "final")][0] == issue2
    assert summary[(utc("2026-12-03T09:00"), "final")][0] == issue3
    # The day-before of 11:00 on the 3rd is the first issue (10:20 + 24 h = 10:20 on the 3rd);
    # of 13:00 it is the second, which is at or before 13:00 of the day before.
    assert summary[(utc("2026-12-03T11:00"), "day_before")][0] == issue1
    assert summary[(utc("2026-12-03T13:00"), "day_before")][0] == issue2
    # No hour of the first day has a day-before: no issue is 24 hours older than it.
    assert (utc("2026-12-02T20:00"), "day_before") not in summary
    # The third issue's day-before starts at 09:00 on the 4th.
    assert summary[(utc("2026-12-04T09:00"), "day_before")][0] == issue3
    assert (utc("2026-12-04T08:00"), "day_before") not in summary or (
        summary[(utc("2026-12-04T08:00"), "day_before")][0] != issue3
    )
    # One row for each key: nothing duplicated by the three writes.
    total = lake.execute("SELECT count(*) FROM lake.gold.endurance_verdict_kept").fetchone()
    distinct = lake.execute(
        "SELECT count(*) FROM (SELECT DISTINCT city_id, valid_at, model, sport, horizon "
        "FROM lake.gold.endurance_verdict_kept)"
    ).fetchone()
    assert total == distinct


def test_a_later_issue_replaces_final_only_from_its_own_first_hour(lake) -> None:  # type: ignore[no-untyped-def]
    first, second = ISSUES[0], ISSUES[1]
    build_gold(lake, *first)
    store(lake)
    assert kept_summary(lake)[(utc("2026-12-02T12:00"), "final")] == (first[0], "favourable")
    build_gold(lake, *second)
    store(lake)
    after = kept_summary(lake)

    assert after[(utc("2026-12-02T12:00"), "final")] == (first[0], "favourable")  # 12:00 < 12:20
    assert after[(utc("2026-12-02T13:00"), "final")] == (second[0], "caution")
    # The first issue's day-before hours (from 11:00 on the 3rd) are replaced from 13:00 on.
    assert after[(utc("2026-12-03T12:00"), "day_before")] == (first[0], "favourable")
    assert after[(utc("2026-12-03T13:00"), "day_before")] == (second[0], "caution")


def test_an_older_issue_stored_late_does_not_replace_a_newer_one(lake) -> None:  # type: ignore[no-untyped-def]
    first, second = ISSUES[0], ISSUES[1]
    build_gold(lake, *second)
    store(lake)
    columns = "city_id, valid_at, model, sport, horizon, issued_at, level"
    before = set(kept(lake, columns))
    build_gold(lake, *first)
    store(lake)

    after = set(kept(lake, columns))
    # What the second issue held stays; the first only adds the hours before the second began
    # (11:00 and 12:00 on the 2nd, which the second does not reach, as their final, and the
    # same hours of the 3rd as their day_before, which the second's starts after).
    assert before <= after
    added = after - before
    assert {(row[1], row[4], row[5]) for row in added} == {
        (utc(f"2026-12-0{day}T{hour}:00"), horizon, first[0])
        for day, horizon in ((2, "final"), (3, "day_before"))
        for hour in (11, 12)
    }
    # Both issues are in the hourly table, once each.
    issues = lake.execute(
        "SELECT issued_at, count(*) FROM lake.gold.endurance_verdict_by_issue GROUP BY 1 ORDER BY 1"
    ).fetchall()
    assert issues == [(first[0], 240), (second[0], 240)]


# --------------------------------------------------------------------------------- retention

NOW = utc("2026-12-05T12:00")


def test_the_retention_deletes_old_issues_and_keeps_every_kept_verdict(lake) -> None:  # type: ignore[no-untyped-def]
    # Issues 10, 8, 7 and 1 days before NOW: with 7 days, the first two go, and the 7-day-old
    # edge stays, as it does for the forecasts.
    issues = [(NOW - timedelta(days=days), FAVOURABLE_RAIN) for days in (10, 8, 7, 1)]
    for issued_at, rain in issues:
        build_gold(lake, issued_at, rain, count=4)
        store(lake)
    kept_before = kept(lake)
    per_issue = len(CITIES) * 4 * len(MODELS) * len(SPORTS)

    deleted = delete_expired_verdicts(lake, 7, NOW)

    assert deleted == 2 * per_issue
    remaining = [
        issued
        for (issued,) in lake.execute(
            "SELECT DISTINCT issued_at FROM lake.gold.endurance_verdict_by_issue ORDER BY 1"
        ).fetchall()
    ]
    assert remaining == [issues[2][0], issues[3][0]]
    assert kept(lake) == kept_before  # not one kept row, old or new
    assert delete_expired_verdicts(lake, 7, NOW) == 0  # idempotent


def test_the_nightly_maintenance_counts_the_verdicts_it_deletes(lake) -> None:  # type: ignore[no-untyped-def]
    build_gold(lake, NOW - timedelta(days=9), FAVOURABLE_RAIN, count=2)
    store(lake)
    build_gold(lake, NOW - timedelta(days=1), FAVOURABLE_RAIN, count=2)
    store(lake)
    per_issue = len(CITIES) * 2 * len(MODELS) * len(SPORTS)

    first = retain_and_compact(lake, 7, NOW)
    second = retain_and_compact(lake, 7, NOW)

    # No forecast table in this lake: its count is None, the verdicts' is the rows deleted.
    assert first == Deleted(forecasts=None, verdicts=per_issue)
    assert second == Deleted(forecasts=None, verdicts=0)
    # The old issue's hours are 9 days old: its kept rows, final and day_before, stay.
    horizons = [
        h
        for (h,) in lake.execute("SELECT horizon FROM lake.gold.endurance_verdict_kept").fetchall()
    ]
    assert horizons.count("final") == 2 * per_issue


# --------------------------------------------------------------------------- the asset's body


def test_the_asset_logs_the_rows_by_model_and_level_and_the_unconverged_hours(  # type: ignore[no-untyped-def]
    lake, monkeypatch
) -> None:
    build_gold(lake, ISSUE, CAUTION_RAIN)
    lake.close()  # the step opens the lake as a run does
    context = MagicMock()
    monkeypatch.setattr(verdicts, "log_memory_peak", lambda c: c.log.info("memory peak"))

    store_issue_verdicts(context)

    (metadata,) = context.add_output_metadata.call_args.args
    assert metadata["rows"] == 2 * HOURS * 4
    assert metadata["watermark"].value == ISSUE.timestamp()
    lines = [call.args[0] for call in context.log.info.call_args_list]
    assert any(line.startswith(f"judged {2 * HOURS} hours of 2 cities") for line in lines)
    assert f"model A, caution: {2 * HOURS * 2} verdicts" in lines
    assert f"model B, caution: {2 * HOURS * 2} verdicts" in lines
    assert "wbgt_not_converged: 0 hours" in lines
    assert lines[-1] == "memory peak"
    connection = attach_lake()
    assert len(hourly(connection)) == 2 * HOURS * 4
    # The step limited DuckDB to what a run's Pod can give it.
    connection.close()


def test_the_step_fails_loudly_when_gold_is_empty(lake) -> None:  # type: ignore[no-untyped-def]
    build_gold(lake, ISSUE, CAUTION_RAIN, cities={})
    lake.close()
    with pytest.raises(VerdictError, match="no issue to judge"):
        store_issue_verdicts(MagicMock())
