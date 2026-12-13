"""The Open-Meteo history's restart, on a DuckLake on disk (ADR-0057, amendment of 2026-12-13).

The lake starts as the pipeline before the amendment left it: history from 2024-02-01, a
Previous Runs table keyed by (city, hour, lead_day) with leads 0 to 7, and dlt's state and
schema to match. The pipeline then runs as the image after the amendment would: a restart, a
normal history run, and live runs. dlt writes through its real DuckLake destination; the
catalog is a SQLite file, where prod's is Postgres, and the files are local. HTTP answers
from synthetic Open-Meteo responses built from each request, so no test reaches the API.

Each run starts with no local dlt state, as a run's Pod does: dlt restores the state and the
schema from the lake, so what the next run sees is what the lake holds.
"""

import shutil
from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import dlt
import pytest
import requests_mock as rm
from data.sources.open_meteo import assets
from dlt.common.destination import Destination
from dlt.destinations.impl.ducklake.configuration import DuckLakeCredentials

from lagom_orchestration.lake import attach_lake, table_has_rows

pipeline = assets.pipeline
CITIES = Path(pipeline.__file__).parents[1] / "tests" / "fixtures" / "cities.csv"
SETTINGS = pipeline.load_config(pipeline.CONFIG_PATH)
OLD_SINCE = date(2024, 2, 1)
NEW_SINCE = SETTINGS.history.since
# The restart's run, then a normal history run nine days later, then live runs that day.
RESTART_AT = datetime(2025, 12, 20, 3, 40, tzinfo=UTC)
NEXT_HISTORY_AT = datetime(2025, 12, 29, 3, 40, tzinfo=UTC)
LIVE_AT = datetime(2025, 12, 29, 8, 20, tzinfo=UTC)
AIR_QUALITY_LIVE_AT = datetime(2025, 12, 29, 10, 20, tzinfo=UTC)
HISTORY_TABLES = ("open_meteo_previous_runs", "open_meteo_air_quality", "open_meteo_era5")


def no_sleep(seconds: float) -> None:
    """Stands in for time.sleep, so the pacer waits for nothing."""


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], Destination[Any, Any]]:
    """dlt's DuckLake destination on disk, and `attach_lake`'s variables for the same lake."""
    catalog = tmp_path / "catalog.sqlite"
    data = f"{tmp_path / 'data'}/"
    for name, value in {
        "LAGOM_LAKE_CATALOG": f"ducklake:sqlite:{catalog}",
        "LAGOM_LAKE_DATA_PATH": data,
        "LAGOM_LAKE_METADATA_SCHEMA": "main",
        "LAGOM_R2_ACCESS_KEY_ID": "test",
        "LAGOM_R2_SECRET_ACCESS_KEY": "test",
        "LAGOM_R2_ENDPOINT": "https://test.invalid",
        "DLT_DATA_DIR": str(tmp_path / "dlt"),
        "RUNTIME__DLTHUB_TELEMETRY": "false",
    }.items():
        monkeypatch.setenv(name, value)

    def destination() -> Destination[Any, Any]:
        # A new Pod: no local state, so dlt restores it from the lake.
        shutil.rmtree(tmp_path / "dlt", ignore_errors=True)
        return dlt.destinations.ducklake(
            credentials=DuckLakeCredentials("lake", catalog=f"sqlite:///{catalog}", storage=data)
        )

    return destination


@pytest.fixture
def api(requests_mock: rm.Mocker) -> list[dict[str, str]]:
    """Answer every Open-Meteo request with the hours and the variables it asks for.

    A history request gets its window; a live one gets `forecast_days` from midnight UTC of
    `TODAY`, which each live run sets. Returns the requests, with their host.
    """
    sent: list[dict[str, str]] = []

    def respond(request: Any, context: Any) -> dict[str, Any]:
        url = urlparse(request.url)
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        sent.append({"host": url.hostname or "", **params})
        if "start_date" in params:
            first = date.fromisoformat(params["start_date"])
            days = (date.fromisoformat(params["end_date"]) - first).days + 1
        else:
            first = TODAY[0]
            days = int(params["forecast_days"])
        start = datetime(first.year, first.month, first.day, tzinfo=UTC)
        hours = [start + timedelta(hours=h) for h in range(24 * days)]
        values = [float(h % 24) for h in range(len(hours))]
        return {
            "utc_offset_seconds": 0,
            "hourly": {
                "time": [moment.strftime("%Y-%m-%dT%H:%M") for moment in hours],
                **{name: values for name in params["hourly"].split(",")},
            },
        }

    requests_mock.get(rm.ANY, json=respond)
    return sent


# The day a live response starts on (midnight UTC of the run's day), set by each live run.
TODAY = [LIVE_AT.date()]


def sql(statement: str) -> list[tuple[Any, ...]]:
    with closing(attach_lake(read_only=True)) as connection:
        return connection.execute(statement).fetchall()


def bronze_tables() -> set[str]:
    return {
        name
        for (name,) in sql(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_catalog = 'lake' AND table_schema = 'bronze' "
            "AND table_name LIKE 'open_meteo_%'"
        )
    }


def columns(table: str) -> set[str]:
    return {
        name
        for (name,) in sql(
            "SELECT column_name FROM information_schema.columns WHERE table_catalog = 'lake' "
            f"AND table_schema = 'bronze' AND table_name = '{table}'"
        )
    }


def stored(destination: Destination[Any, Any]) -> dlt.Pipeline:
    """The pipeline as a new Pod sees it: the state and the schema restored from the lake."""
    restored = dlt.pipeline(
        pipeline_name=pipeline.SOURCE_NAME, destination=destination, dataset_name="bronze"
    )
    restored.sync_destination()
    return restored


def load_the_old_shape(destination: Destination[Any, Any]) -> None:
    """The lake as the pipeline before 2026-12-13 left it, two days into its history.

    The same source, resources, tables, hints and state as that pipeline wrote: Previous
    Runs long, with `lead_day` 0 to 7 in its key (leads 1 to 7 with five variables), a
    forecast, air quality and ERA5, the cities, and the history's progress from 2024-02-01.
    """
    cities = pipeline.load_cities(CITIES)
    weather = SETTINGS.endpoints["previous_runs"].variables
    core = ("temperature_2m", "relative_humidity_2m", "precipitation", "wind_speed_10m")
    hours = [datetime(2024, 2, 1, tzinfo=UTC) + timedelta(hours=h) for h in range(48)]

    def measurements() -> Iterator[Any]:
        state = dlt.current.resource_state().setdefault("history", {})
        for name in ("previous_runs", "air_quality", "era5"):
            through = {city.city_id: "2024-02-03" for city in cities}
            state[name] = {"since": OLD_SINCE.isoformat(), "through": through}
        previous_runs = [
            {
                "city_id": city.city_id,
                "valid_at": moment,
                "lead_day": lead,
                **{name: 1.0 for name in (weather if lead == 0 else core)},
            }
            for city in cities
            for moment in hours
            for lead in range(8)
        ]
        yield dlt.mark.with_table_name(previous_runs, "open_meteo_previous_runs")
        for table, variables, stamp in (
            ("open_meteo_era5", SETTINGS.endpoints["era5"].variables, {}),
            (
                "open_meteo_air_quality",
                SETTINGS.endpoints["air_quality"].variables,
                {"fetched_at": hours[-1]},
            ),
            ("open_meteo_forecast", weather, {"issued_at": hours[-1]}),
        ):
            rows = [
                {"city_id": c.city_id, "valid_at": m, **stamp, **{v: 2.0 for v in variables}}
                for c in cities
                for m in hours
            ]
            yield dlt.mark.with_table_name(rows, table)

    @dlt.source(name=pipeline.SOURCE_NAME)
    def old() -> Iterator[Any]:
        yield dlt.resource(
            [city.as_row() for city in cities],
            name=pipeline.CITIES_RESOURCE_NAME,
            table_name=SETTINGS.cities_table,
            write_disposition="replace",
            primary_key="city_id",
            columns={
                name: {"data_type": kind, "nullable": False}
                for name, kind in pipeline.CITY_COLUMN_TYPES.items()
            },
        )
        resource = dlt.resource(measurements, name=pipeline.RESOURCE_NAME)
        for table, key, extra in (
            (
                "open_meteo_previous_runs",
                ["city_id", "valid_at", "lead_day"],
                {"lead_day": "bigint"},
            ),
            ("open_meteo_era5", ["city_id", "valid_at"], {}),
            ("open_meteo_air_quality", ["city_id", "valid_at"], {"fetched_at": "timestamp"}),
            (
                "open_meteo_forecast",
                ["city_id", "valid_at", "issued_at"],
                {"issued_at": "timestamp"},
            ),
        ):
            resource.apply_hints(
                table_name=table,
                create_table_variant=True,
                write_disposition="merge",
                primary_key=key,
                columns={
                    "city_id": {"data_type": "text", "nullable": False},
                    "valid_at": {"data_type": "timestamp", "nullable": False},
                    **{n: {"data_type": t, "nullable": False} for n, t in extra.items()},
                },
            )
        yield resource

    dlt.pipeline(
        pipeline_name=pipeline.SOURCE_NAME, destination=destination, dataset_name="bronze"
    ).run(old())


def history(destination: Destination[Any, Any], now: datetime, **kwargs: Any) -> Any:
    return pipeline.run_history(
        destination,
        now=now,
        subset="all",
        max_weighted_calls=3_000,
        cities_path=CITIES,
        sleep=no_sleep,
        **kwargs,
    )


def live(destination: Destination[Any, Any], now: datetime) -> tuple[str, ...]:
    """A live run at `now`, asking for what the live asset would, from what the lake holds."""
    TODAY[0] = now.date()

    def air_quality_loaded() -> bool:
        with closing(attach_lake(read_only=True)) as connection:
            return table_has_rows(connection, "bronze", "open_meteo_air_quality")

    resources = tuple(assets.live_resources(now, air_quality_loaded))
    pipeline.run_live(
        destination,
        now=now,
        subset="all",
        resources=resources,
        cities_path=CITIES,
        sleep=no_sleep,
    )
    return resources


def test_the_old_lake_refuses_a_normal_run_and_names_the_restart(
    lake: Callable[[], Destination[Any, Any]], api: list[dict[str, str]]
) -> None:
    load_the_old_shape(lake())

    with pytest.raises(
        pipeline.HistoryStateError,
        match=r"started from 2024-02-01, not 2025-12-01.*lagom/open-meteo-restart=true",
    ):
        history(lake(), RESTART_AT)

    assert api == []
    assert "lead_day" in columns("open_meteo_previous_runs")


def test_a_restart_drops_the_old_lake_and_the_history_resumes_from_it(
    lake: Callable[[], Destination[Any, Any]], api: list[dict[str, str]]
) -> None:
    load_the_old_shape(lake())
    assert bronze_tables() == {"open_meteo_cities", "open_meteo_forecast", *HISTORY_TABLES}

    # (a) The restart: every table of the source dropped, with its state and schema entries,
    # and the history loaded again from history.since, Previous Runs in its new shape.
    report = history(lake(), RESTART_AT, restart=True)

    assert report.remaining_requests == 0
    # The forecast is a live table: gone until the next live run.
    assert bronze_tables() == {"open_meteo_cities", *HISTORY_TABLES}
    weather = set(SETTINGS.endpoints["previous_runs"].variables)
    assert columns("open_meteo_previous_runs") == {
        "city_id",
        "valid_at",
        *weather,
        "_dlt_load_id",
        "_dlt_id",
    }
    for table in HISTORY_TABLES:
        ((first, rows, keys),) = sql(
            "SELECT min(valid_at)::DATE, count(*), count(DISTINCT (city_id, valid_at)) "
            f"FROM lake.bronze.{table}"
        )
        assert first == NEW_SINCE, table  # nothing from before the window
        assert rows == keys, table
    # Previous Runs and air quality to yesterday, ERA5 to 5 days ago: 2 cities, hourly.
    assert sql("SELECT count(*) FROM lake.bronze.open_meteo_previous_runs") == [(2 * 19 * 24,)]
    assert sql("SELECT count(*) FROM lake.bronze.open_meteo_era5") == [(2 * 15 * 24,)]

    restored = stored(lake())
    previous_runs = restored.default_schema.tables["open_meteo_previous_runs"]["columns"]
    assert "lead_day" not in previous_runs
    assert {n for n, c in previous_runs.items() if c.get("primary_key")} == {"city_id", "valid_at"}
    assert "open_meteo_forecast" not in restored.default_schema.tables
    progress = restored.state["sources"][pipeline.SOURCE_NAME]["resources"][pipeline.RESOURCE_NAME][
        "history"
    ]
    assert {name: entry["since"] for name, entry in progress.items()} == {
        name: NEW_SINCE.isoformat() for name in ("previous_runs", "air_quality", "era5")
    }
    assert set(progress["previous_runs"]["through"].values()) == {"2025-12-20"}
    assert set(progress["era5"]["through"].values()) == {"2025-12-16"}

    # The freshness check's expression (_open_meteo__sources.yml) reads the load's time
    # from the rows dlt wrote: within the run, not the hours of data.
    ((loaded_at, load_time),) = sql(
        "SELECT max(to_timestamp(cast(_dlt_load_id AS DOUBLE))), "
        "(SELECT max(inserted_at) FROM lake.bronze._dlt_loads) "
        "FROM lake.bronze.open_meteo_previous_runs"
    )
    assert timedelta(0) <= load_time - loaded_at < timedelta(minutes=5)

    # (b) The next normal run resumes from the restored state: only the days after it.
    api.clear()
    resumed = history(lake(), NEXT_HISTORY_AT)

    starts = {(r["host"].split(".")[0], r["start_date"]) for r in api}
    assert starts == {
        ("previous-runs-api", "2025-12-20"),
        ("air-quality-api", "2025-12-20"),
        ("archive-api", "2025-12-16"),
    }
    assert resumed.requests == 6
    ((rows, keys),) = sql(
        "SELECT count(*), count(DISTINCT (city_id, valid_at)) "
        "FROM lake.bronze.open_meteo_previous_runs"
    )
    assert rows == keys == 2 * 28 * 24

    # (c) The next live run recreates the forecast. The history's air-quality backfill has
    # already made that table, with rows, so a live run outside the two air-quality hours
    # asks for the forecast alone, and the newest air quality (today and the days ahead)
    # waits for the next air-quality hour.
    assert live(lake(), LIVE_AT) == ("forecast",)

    assert bronze_tables() == {"open_meteo_cities", "open_meteo_forecast", *HISTORY_TABLES}
    assert sql("SELECT count(*) FROM lake.bronze.open_meteo_forecast") == [(2 * 7 * 24,)]
    assert sql("SELECT count(*) FROM lake.bronze.open_meteo_cities") == [(2,)]
    assert sql("SELECT max(valid_at)::DATE FROM lake.bronze.open_meteo_air_quality") == [
        (date(2025, 12, 28),)
    ]

    assert live(lake(), AIR_QUALITY_LIVE_AT) == ("forecast", "air_quality")

    assert sql("SELECT max(valid_at)::DATE FROM lake.bronze.open_meteo_air_quality") == [
        (date(2026, 1, 2),)
    ]
