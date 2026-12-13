"""The incremental `fct_conditions_hourly` equals a full rebuild, whatever the order of the loads.

Runs dbt for real (the `lake` target, a DuckLake on disk) over the CI fixture's bronze
tables, delivered as a pipeline would deliver them: a load at a time, each row written with
the id of its load, a row loaded again replacing the old one (dlt's merge). After each load
the incremental table is compared, row for row, with the table dbt rebuilds whole.
"""

import os
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest

from lagom_orchestration.lake import attach_lake

WAREHOUSE = Path(__file__).resolve().parents[2] / "warehouse"
FIXTURE = WAREHOUSE / "ci" / "bronze_open_meteo.sql"
TABLE = "lake.gold.fct_conditions_hourly"
PREVIOUS_RUNS = (
    "bronze.open_meteo_previous_runs",
    "seed.previous_runs",
    "city_id, valid_at",
)
AIR_QUALITY = ("bronze.open_meteo_air_quality", "seed.air_quality", "city_id, valid_at")
HOURS = {0: "2026-11-20 00:00:00+00", 1: "2026-11-20 01:00:00+00", 2: "2026-11-20 02:00:00+00"}


def sql(*statements: str) -> list[tuple[object, ...]]:
    """Run statements on the lake and return the last one's rows, then let go of the catalog.

    The catalog is a file here, and DuckDB allows one process to hold it, so it is open
    only between dbt runs.
    """
    connection = attach_lake()
    try:
        connection.execute("USE lake")
        rows: list[tuple[object, ...]] = []
        for statement in statements:
            cursor = connection.execute(statement)
            rows = cursor.fetchall() if cursor.description else []
        return rows
    finally:
        connection.close()


@pytest.fixture
def lake(tmp_path, monkeypatch):  # type: ignore[no-untyped-def]
    """A DuckLake on disk with the fixture's bronze held back in `seed`, and dbt's environment."""
    for name, value in {
        "LAGOM_LAKE_CATALOG": f"ducklake:{tmp_path / 'catalog.ducklake'}",
        "LAGOM_LAKE_DATA_PATH": f"{tmp_path / 'data'}/",
        "LAGOM_LAKE_METADATA_SCHEMA": "main",
        "LAGOM_R2_ACCESS_KEY_ID": "test",
        "LAGOM_R2_SECRET_ACCESS_KEY": "test",
        "LAGOM_R2_ENDPOINT": "https://test.invalid",
    }.items():
        monkeypatch.setenv(name, value)
    sql(
        FIXTURE.read_text(),
        "CREATE SCHEMA seed",
        f"CREATE TABLE {PREVIOUS_RUNS[1]} AS SELECT * FROM {PREVIOUS_RUNS[0]}",
        f"CREATE TABLE {AIR_QUALITY[1]} AS SELECT * FROM {AIR_QUALITY[0]}",
        f"DELETE FROM {PREVIOUS_RUNS[0]}",
        f"DELETE FROM {AIR_QUALITY[0]}",
        "CREATE SCHEMA probe",
    )
    # The dimension, an ancestor of the fact, joins the heat-region seed, which `run` does not load.
    dbt(tmp_path, "seed")
    dbt(tmp_path, "run", "--select", "+fct_conditions_hourly")
    return tmp_path


def dbt(tmp_path: Path, *args: str) -> None:
    done = subprocess.run(
        [
            "dbt",
            *args,
            "--target",
            "lake",
            "--no-partial-parse",
            "--project-dir",
            str(WAREHOUSE),
            "--profiles-dir",
            str(WAREHOUSE),
            "--target-path",
            str(tmp_path / "target"),
            "--log-path",
            str(tmp_path / "logs"),
        ],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout[-3000:]


def load(
    kind: tuple[str, str, str], load_id: str, *, where: str = "true", replace: str = ""
) -> None:
    """One load: the seed rows that match, written with `load_id`, replacing any older row.

    `replace` is a DuckDB `* REPLACE` clause that revises a value, as a later forecast would.
    """
    table, seed, key = kind
    revision = f", {replace}" if replace else ""
    sql(
        f"DELETE FROM {table} WHERE ({key}) IN (SELECT ({key}) FROM {seed} WHERE {where})",
        f"INSERT INTO {table} SELECT * REPLACE ('{load_id}' AS _dlt_load_id{revision}) "
        f"FROM {seed} WHERE {where}",
    )


def hour(*hours: int) -> str:
    return "valid_at IN (" + ", ".join(f"'{HOURS[h]}'" for h in hours) + ")"


def build(tmp_path: Path) -> None:
    dbt(tmp_path, "run", "--select", "fct_conditions_hourly")


def equals_a_full_rebuild(tmp_path: Path) -> int:
    """The table as dbt has built it, against the table dbt rebuilds whole from the same bronze.

    Returns the number of rows. The incremental table is put back afterwards, so that the
    next load builds on it, not on the rebuild.
    """
    sql(f"CREATE OR REPLACE TABLE probe.incremental AS SELECT * FROM {TABLE}")
    dbt(tmp_path, "run", "--full-refresh", "--select", "fct_conditions_hourly")
    sql(f"CREATE OR REPLACE TABLE probe.rebuilt AS SELECT * FROM {TABLE}")
    only_incremental = sql("SELECT * FROM probe.incremental EXCEPT SELECT * FROM probe.rebuilt")
    only_rebuilt = sql("SELECT * FROM probe.rebuilt EXCEPT SELECT * FROM probe.incremental")
    assert only_incremental == [] and only_rebuilt == []
    ((rows, keys),) = sql("SELECT count(*), count(DISTINCT (city_id, valid_at)) FROM probe.rebuilt")
    assert rows == keys
    sql(f"CREATE OR REPLACE TABLE {TABLE} AS SELECT * FROM probe.incremental")
    return int(rows)  # type: ignore[call-overload]


def complete() -> int:
    ((count,),) = sql(f"SELECT count(*) FILTER (WHERE is_complete) FROM {TABLE}")
    return int(count)  # type: ignore[call-overload]


def test_air_quality_for_older_hours_after_weather_for_later_ones_completes_them(lake) -> None:  # type: ignore[no-untyped-def]
    """The backfill's order: weather first, then air quality, the newest hours before the oldest."""
    load(PREVIOUS_RUNS, "100.1")
    build(lake)
    assert equals_a_full_rebuild(lake) == 6
    assert complete() == 0  # no air quality yet

    load(AIR_QUALITY, "200.25", where=hour(2))
    build(lake)
    assert equals_a_full_rebuild(lake) == 6
    assert complete() == 2

    # Older hours, delivered after newer ones: a window on valid_at would never rebuild them.
    load(AIR_QUALITY, "300.5", where=hour(0, 1))
    build(lake)
    assert equals_a_full_rebuild(lake) == 6
    assert complete() == 6

    # A revision of the weather of one hour, and of the air quality of another.
    load(
        PREVIOUS_RUNS,
        "400.0625",
        where=f"city_id = 'madrid' AND {hour(1)}",
        replace="temperature_2m + 5 AS temperature_2m",
    )
    load(
        AIR_QUALITY,
        "400.0625",
        where=f"city_id = 'delhi' AND {hour(0)}",
        replace="pm2_5 + 100 AS pm2_5",
    )
    build(lake)
    assert equals_a_full_rebuild(lake) == 6
    assert sql(f"SELECT temperature_c FROM {TABLE} WHERE city_id = 'madrid' AND {hour(1)}") == [
        (19.5,)
    ]
    assert sql(f"SELECT pm2_5_ugm3 FROM {TABLE} WHERE city_id = 'delhi' AND {hour(0)}") == [
        (115.0,)
    ]

    # The same rows loaded again, under new ids, change nothing but the ids.
    load(PREVIOUS_RUNS, "500.1")
    load(AIR_QUALITY, "500.1")
    build(lake)
    assert equals_a_full_rebuild(lake) == 6


def test_weather_arriving_after_its_air_quality_is_built_with_it(lake) -> None:  # type: ignore[no-untyped-def]
    """The other order: air quality for all hours first, the weather in two loads, newest first."""
    load(AIR_QUALITY, "100.5")
    build(lake)
    assert equals_a_full_rebuild(lake) == 0  # no weather, so no hour yet

    load(PREVIOUS_RUNS, "200.1", where=hour(2))
    build(lake)
    assert equals_a_full_rebuild(lake) == 2
    assert complete() == 2

    load(PREVIOUS_RUNS, "300.1", where=hour(0, 1))
    build(lake)
    assert equals_a_full_rebuild(lake) == 6
    assert complete() == 6


def test_an_hour_no_load_touched_is_not_rebuilt(lake) -> None:  # type: ignore[no-untyped-def]
    load(PREVIOUS_RUNS, "100.1")
    load(AIR_QUALITY, "100.1")
    build(lake)
    # Marked by hand: an hour a build reads again would lose the mark.
    sql(f"UPDATE {TABLE} SET temperature_c = -999 WHERE city_id = 'delhi' AND {hour(0)}")

    load(AIR_QUALITY, "200.1", where=f"city_id = 'madrid' AND {hour(2)}")
    build(lake)

    assert sql(f"SELECT count(*) FROM {TABLE} WHERE temperature_c = -999") == [(1,)]
    assert sql(
        f"SELECT air_quality_load_id FROM {TABLE} WHERE city_id = 'madrid' AND {hour(2)}"
    ) == [(Decimal("200.10000000"),)]


def test_a_restart_needs_the_full_rebuild_its_tag_makes(lake) -> None:  # type: ignore[no-untyped-def]
    """A restart drops bronze's hours before the new start; only a full rebuild drops them here.

    The incremental build only adds and replaces keys, so the hours bronze no longer holds would
    stay in gold for good. That is why the restart tag rebuilds whole (dbt_build_args).
    """
    load(PREVIOUS_RUNS, "100.1")
    load(AIR_QUALITY, "100.1")
    build(lake)
    assert sql(f"SELECT count(*) FROM {TABLE}") == [(6,)]
    # The restart: the tables dropped and loaded again from a later start, under a new load.
    sql(f"DELETE FROM {PREVIOUS_RUNS[0]}", f"DELETE FROM {AIR_QUALITY[0]}")
    load(PREVIOUS_RUNS, "200.1", where=hour(1, 2))
    load(AIR_QUALITY, "200.1", where=hour(1, 2))

    build(lake)
    assert sql(f"SELECT count(*) FROM {TABLE} WHERE {hour(0)}") == [(2,)]  # kept, wrongly

    dbt(lake, "run", "--full-refresh", "--select", "fct_conditions_hourly")
    assert sql(f"SELECT count(*), count(*) FILTER (WHERE {hour(0)}) FROM {TABLE}") == [(4, 0)]
