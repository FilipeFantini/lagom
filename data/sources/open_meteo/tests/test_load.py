"""Loading the recorded responses through the real dlt pipeline into a throwaway DuckDB file."""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import requests
import requests_mock as rm
from dlt.common.destination import Destination

import pipeline
from conftest import (
    CITIES_FIXTURE,
    HISTORY_FIRST_DAY,
    HISTORY_LAST_DAY,
    NOW,
    SINCE,
    UNTIL,
    counts,
    load_fixture,
    no_sleep,
    query,
)

Serve = Callable[..., None]
Sent = Callable[[], list[dict[str, str]]]
MakeConfig = Callable[..., Path]


def live(destination: Destination[Any, Any], config: Path, **kwargs: Any) -> pipeline.RunReport:
    options: dict[str, Any] = {
        "now": NOW,
        "subset": "all",
        "config_path": config,
        "cities_path": CITIES_FIXTURE,
        "sleep": no_sleep,
    }
    options.update(kwargs)
    return pipeline.run_live(destination, **options)


def history(destination: Destination[Any, Any], config: Path, **kwargs: Any) -> pipeline.RunReport:
    options: dict[str, Any] = {
        "now": NOW,
        "subset": "all",
        "config_path": config,
        "cities_path": CITIES_FIXTURE,
        "since": SINCE,
        "until": UNTIL,
        "max_weighted_calls": 10_000,
        "sleep": no_sleep,
    }
    options.update(kwargs)
    return pipeline.run_history(destination, **options)


# Four days from 2026-11-14 in two-day chunks, three resources, two cities: 12 requests.
HISTORY_COUNTS = {
    "open_meteo_cities": 2,
    "open_meteo_air_quality": 2 * 96,
    "open_meteo_previous_runs": 2 * 96,
    "open_meteo_era5": 2 * 96,
}
LIVE_COUNTS = {
    "open_meteo_cities": 2,
    "open_meteo_forecast": 2 * 48,
    "open_meteo_air_quality": 2 * 48,
}


# ------------------------------------------------------------------------------ live


def test_a_live_run_loads_typed_forecast_and_air_quality_rows(
    serve: Serve, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()

    report = live(destination, config_path)

    assert counts(destination) == LIVE_COUNTS
    assert report.rows == LIVE_COUNTS
    types = dict(
        query(
            destination,
            "select table_name || '.' || column_name, data_type from information_schema.columns "
            "where table_schema = 'bronze' and table_name like 'open_meteo_%'",
        )
    )
    assert types["open_meteo_forecast.valid_at"] == "TIMESTAMP WITH TIME ZONE"
    assert types["open_meteo_forecast.issued_at"] == "TIMESTAMP WITH TIME ZONE"
    assert types["open_meteo_air_quality.fetched_at"] == "TIMESTAMP WITH TIME ZONE"
    assert types["open_meteo_forecast.temperature_2m"] == "DOUBLE"
    assert types["open_meteo_forecast.is_day"] == "DOUBLE"  # 0 and 1 arrive as integers
    assert types["open_meteo_air_quality.us_aqi"] == "DOUBLE"
    assert types["open_meteo_air_quality.ragweed_pollen"] == "DOUBLE"
    assert types["open_meteo_cities.in_staging"] == "BOOLEAN"
    assert types["open_meteo_cities.elevation_m"] == "BIGINT"
    # Timestamps are UTC: the first fixture hour is midnight UTC, not shifted.
    assert query(
        destination,
        "select min(valid_at at time zone 'UTC')::varchar from bronze.open_meteo_forecast",
    ) == [("2026-11-28 00:00:00",)]


def test_a_live_run_asks_for_exactly_the_documented_variables_in_utc(
    serve: Serve, sent: Sent, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()

    live(destination, config_path)

    forecast, _, air_quality, _ = sent()
    assert forecast["host"] == "api.open-meteo.com"
    assert forecast["hourly"].split(",") == [
        *("temperature_2m", "relative_humidity_2m", "dew_point_2m", "surface_pressure"),
        *("precipitation", "cloud_cover", "wind_speed_10m", "wind_direction_10m"),
        *("wind_gusts_10m", "shortwave_radiation", "direct_radiation", "diffuse_radiation"),
        *("uv_index", "is_day", "wet_bulb_temperature_2m", "vapour_pressure_deficit"),
        "sunshine_duration",
    ]
    assert (forecast["latitude"], forecast["longitude"]) == ("28.65195", "77.23149")
    assert (forecast["timezone"], forecast["forecast_days"]) == ("GMT", "2")
    assert air_quality["host"] == "air-quality-api.open-meteo.com"
    assert air_quality["hourly"].split(",") == [
        *("pm10", "pm2_5", "carbon_monoxide", "nitrogen_dioxide", "sulphur_dioxide", "ozone"),
        *("dust", "uv_index", "us_aqi", "european_aqi"),
        *(f"{p}_pollen" for p in ("alder", "birch", "grass", "mugwort", "olive", "ragweed")),
    ]
    assert air_quality["timezone"] == "GMT"


def test_a_second_live_run_in_the_same_hour_adds_no_rows(
    serve: Serve, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()
    live(destination, config_path)

    live(destination, config_path, now=NOW + timedelta(minutes=14))

    assert counts(destination) == LIVE_COUNTS
    assert query(
        destination,
        "select count(distinct issued_at at time zone 'UTC') from bronze.open_meteo_forecast",
    ) == [(1,)]


def test_issued_at_is_the_run_time_floored_to_the_hour(
    serve: Serve, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()

    live(destination, config_path, now=datetime(2026, 11, 28, 20, 59, 59, 999999, tzinfo=UTC))
    live(destination, config_path, now=datetime(2026, 11, 28, 21, 0, 0, tzinfo=UTC))

    assert query(
        destination,
        "select (issued_at at time zone 'UTC')::varchar, count(*) from bronze.open_meteo_forecast "
        "group by 1 order by 1",
    ) == [("2026-11-28 20:00:00", 96), ("2026-11-28 21:00:00", 96)]
    # A new issue is new rows (every forecast is kept), and air quality is not: latest wins.
    assert counts(destination)["open_meteo_air_quality"] == 2 * 48


def test_air_quality_keeps_the_latest_value_and_its_fetch_time(
    serve: Serve, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()
    live(destination, config_path)
    bumped = 3.5

    def change(resource: str, city: str, body: dict[str, Any]) -> dict[str, Any]:
        if resource == "air_quality" and city == "delhi":
            body["hourly"]["pm2_5"] = [bumped] * len(body["hourly"]["time"])
        return body

    serve(change)
    live(destination, config_path, now=NOW + timedelta(hours=12))

    assert counts(destination)["open_meteo_air_quality"] == 2 * 48
    assert query(
        destination,
        "select distinct pm2_5, (fetched_at at time zone 'UTC')::varchar "
        "from bronze.open_meteo_air_quality where city_id = 'delhi'",
    ) == [(bumped, "2026-11-29 08:45:30")]
    # Madrid's rows were sent unchanged, but they are also stamped by the latest fetch.
    assert query(
        destination,
        "select count(distinct fetched_at) from bronze.open_meteo_air_quality "
        "where city_id = 'madrid'",
    ) == [(1,)]


def test_only_staging_cities_are_requested_and_kept_when_asked(
    serve: Serve, sent: Sent, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()

    report = live(destination, config_path, subset="staging")

    assert {request["latitude"] for request in sent()} == {"28.65195"}  # Delhi only
    assert len(sent()) == 2
    assert counts(destination) == {
        "open_meteo_cities": 1,
        "open_meteo_forecast": 48,
        "open_meteo_air_quality": 48,
    }
    assert report.requests == 2


def test_the_city_table_is_replaced_not_accumulated(
    serve: Serve, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()
    live(destination, config_path)

    live(destination, config_path, subset="staging")

    assert query(destination, "select city_id, in_staging from bronze.open_meteo_cities") == [
        ("delhi", True)
    ]


def test_a_live_run_logs_and_reports_its_weighted_calls(
    serve: Serve,
    destination: Destination[Any, Any],
    config_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    serve()

    with caplog.at_level(logging.INFO, logger="open_meteo"):
        report = live(destination, config_path)

    # Two cities, forecast of 17 variables over 2 days (1.7) and air quality of 16 (1.6).
    assert report.requests == 4
    assert report.weighted_calls == pytest.approx(2 * 1.7 + 2 * 1.6)
    assert "4 requests, 6.6 weighted calls" in caplog.text


@pytest.mark.parametrize(
    ("resource", "message"),
    [
        ("forecast", r"forecast.*'madrid'.*utc_offset_seconds is 3600"),
        ("air_quality", r"air_quality.*'delhi'.*utc_offset_seconds is 3600"),
    ],
)
def test_a_response_that_is_not_utc_fails_the_run_and_loads_nothing(
    serve: Serve,
    destination: Destination[Any, Any],
    config_path: Path,
    resource: str,
    message: str,
) -> None:
    def change(name: str, city: str, body: dict[str, Any]) -> dict[str, Any]:
        if name == resource and city == ("madrid" if name == "forecast" else "delhi"):
            body["utc_offset_seconds"] = 3600
        return body

    serve(change)

    with pytest.raises(pipeline.OpenMeteoError, match=message):
        live(destination, config_path)

    assert counts(destination) == {}


def test_a_ragged_response_fails_the_run_naming_the_variable(
    serve: Serve, destination: Destination[Any, Any], config_path: Path
) -> None:
    def change(name: str, city: str, body: dict[str, Any]) -> dict[str, Any]:
        if name == "forecast":
            body["hourly"]["cloud_cover"].pop()
        return body

    serve(change)

    with pytest.raises(pipeline.OpenMeteoError, match=r"'cloud_cover' has length 47"):
        live(destination, config_path)


def test_a_stale_forecast_is_rejected(
    serve: Serve, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()

    with pytest.raises(pipeline.OpenMeteoError, match=r"not at today \(2026-12-05\)"):
        live(destination, config_path, now=NOW + timedelta(days=7))


# ----------------------------------------------------------------------------- history


def test_a_history_run_loads_every_resource_by_key(
    serve: Serve, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()

    report = history(destination, config_path)

    assert counts(destination) == HISTORY_COUNTS
    assert report.requests == 12
    assert (report.remaining_requests, report.remaining_weighted_calls) == (0, 0.0)
    # Previous runs is the model's own value for each hour: one row per city and hour, every
    # variable set.
    assert query(
        destination,
        "select count(*), count(temperature_2m), count(wind_gusts_10m), "
        "count(dew_point_2m), count(uv_index) from bronze.open_meteo_previous_runs",
    ) == [(192, 192, 192, 192, 192)]
    # The key is unique in every table.
    for table, key in (
        ("open_meteo_previous_runs", "city_id, valid_at"),
        ("open_meteo_era5", "city_id, valid_at"),
        ("open_meteo_air_quality", "city_id, valid_at"),
    ):
        assert query(
            destination,
            f"select count(*) - count(distinct ({key})) from bronze.{table}",
        ) == [(0,)]
    # ERA5 has no UV index: neither the request nor the column.
    columns = {
        name
        for (name,) in query(
            destination,
            "select column_name from information_schema.columns "
            "where table_schema = 'bronze' and table_name = 'open_meteo_era5'",
        )
    }
    assert "uv_index" not in columns and "sunshine_duration" in columns
    # Previous runs has the key and the 17 weather variables, and no lead.
    columns = {
        name
        for (name,) in query(
            destination,
            "select column_name from information_schema.columns "
            "where table_schema = 'bronze' and table_name = 'open_meteo_previous_runs'",
        )
        if not name.startswith("_dlt_")
    }
    weather = pipeline.load_config(config_path).endpoints["previous_runs"].variables
    assert columns == {"city_id", "valid_at", *weather}


def test_history_requests_are_windows_of_at_most_the_chunk_in_utc(
    serve: Serve, sent: Sent, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()

    history(destination, config_path)

    requests_sent = sent()
    assert len(requests_sent) == 12
    assert {(r["start_date"], r["end_date"]) for r in requests_sent} == {
        ("2026-11-14", "2026-11-15"),
        ("2026-11-16", "2026-11-17"),
    }
    assert {r["timezone"] for r in requests_sent} == {"GMT"}
    # Time order: both resources of one chunk before the next chunk.
    assert [r["start_date"] for r in requests_sent] == ["2026-11-14"] * 6 + ["2026-11-16"] * 6
    previous = next(r for r in requests_sent if r["host"] == "previous-runs-api.open-meteo.com")
    weather = pipeline.load_config(config_path).endpoints["previous_runs"].variables
    assert previous["hourly"].split(",") == list(weather)  # the 17 variables, no lead
    assert (
        "uv_index"
        not in next(r for r in requests_sent if r["host"].startswith("archive"))["hourly"]
    )


def test_a_finished_history_loads_nothing_new_and_asks_for_nothing(
    serve: Serve, sent: Sent, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()
    history(destination, config_path)
    before = counts(destination)
    asked = len(sent())

    report = history(destination, config_path)

    assert counts(destination) == before
    assert len(sent()) == asked
    assert report.requests == 0
    assert report.rows == {"open_meteo_cities": 2}


def test_a_window_loaded_again_by_another_run_merges(
    serve: Serve,
    destination: Destination[Any, Any],
    config_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve()
    history(destination, config_path)
    before = counts(destination)

    # A pipeline with no memory of the first one's progress asks for the same days again.
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "elsewhere"))
    history(destination, config_path)

    assert counts(destination) == before


def test_the_budget_stops_cleanly_and_the_next_run_resumes(
    serve: Serve, sent: Sent, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()
    # A two-day chunk costs 1.7 for previous runs, 1.6 for air quality and 1.6 for ERA5, per city.
    first = history(destination, config_path, max_weighted_calls=4.0)

    assert first.requests == 2  # 1.7 + 1.7, then 1.6 does not fit in the 0.6 left
    assert first.weighted_calls == pytest.approx(3.4)
    assert first.remaining_requests == 10
    assert first.rows["open_meteo_cities"] == 2  # one pipeline run: the whole budget stopped it
    # Every request of the history weighs 19.6 in all (two chunks, two cities, 1.7 + 1.6 + 1.6).
    assert first.remaining_weighted_calls == pytest.approx(19.6 - 3.4)
    assert counts(destination)["open_meteo_previous_runs"] == 2 * 48
    assert "open_meteo_era5" not in counts(destination)

    second = history(destination, config_path, max_weighted_calls=10_000)

    assert counts(destination) == HISTORY_COUNTS
    assert second.requests == 12 - first.requests
    assert second.remaining_requests == 0
    # In all, no request was made twice.
    windows = [(r["host"], r["latitude"], r["start_date"]) for r in sent()]
    assert len(windows) == len(set(windows)) == 12


def test_a_budget_too_small_for_the_next_request_asks_for_nothing(
    serve: Serve, sent: Sent, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()

    report = history(destination, config_path, max_weighted_calls=1.5)  # the first weighs 1.7

    assert (report.requests, report.weighted_calls) == (0, 0.0)
    assert report.remaining_requests == 12
    assert sent() == []


def test_batches_commit_as_they_go_and_leave_the_same_data(
    serve: Serve, sent: Sent, destination: Destination[Any, Any], make_config: MakeConfig
) -> None:
    serve()

    # Each request weighs 1.6 or 1.7, so a batch holds one.
    report = history(destination, make_config(history__batch_weighted_calls=2.0))

    assert counts(destination) == HISTORY_COUNTS
    assert report.requests == 12
    # The city table goes with every pipeline run, 2 rows each: several batches ran.
    assert report.rows["open_meteo_cities"] >= 2 * 12


def test_a_failure_keeps_what_earlier_batches_loaded_and_the_rerun_completes(
    serve: Serve,
    sent: Sent,
    requests_mock: rm.Mocker,
    destination: Destination[Any, Any],
    make_config: MakeConfig,
) -> None:
    serve()
    config = make_config(history__batch_weighted_calls=11.0)
    # The ERA5 request of the first chunk for Madrid fails with a spent quota.
    requests_mock.get(
        rm.ANY,
        additional_matcher=lambda r: (
            "archive-api" in r.url and "40.4165" in r.url and "2026-11-16" in r.url
        ),
        status_code=429,
        json={
            "error": True,
            "reason": "Daily API request limit exceeded. Please try again tomorrow.",
        },
    )

    with pytest.raises(
        pipeline.OpenMeteoError, match=r"Daily API request limit exceeded"
    ) as failure:
        history(destination, config)

    message = str(failure.value)
    # The whole prefix, compared from the start: the message names the
    # resource, its endpoint and the city, in that order.
    assert message.startswith(
        "era5 (https://archive-api.open-meteo.com/v1/archive) for city 'madrid'"
    )
    assert "HTTP 429 after 4 attempts" in message
    committed = counts(destination)
    assert committed["open_meteo_previous_runs"] > 0  # earlier batches are kept
    assert committed["open_meteo_era5"] < HISTORY_COUNTS["open_meteo_era5"]

    requests_mock.reset_mock()
    serve()
    history(destination, config)

    assert counts(destination) == HISTORY_COUNTS
    # The rerun did not repeat what was loaded.
    assert len(sent()) < 12


def test_extending_the_window_loads_only_the_new_days(
    serve: Serve, sent: Sent, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()
    history(destination, config_path, until=HISTORY_FIRST_DAY + timedelta(days=1))
    assert counts(destination)["open_meteo_era5"] == 2 * 48
    asked = len(sent())

    history(destination, config_path, until=HISTORY_LAST_DAY)

    assert counts(destination) == HISTORY_COUNTS
    assert {r["start_date"] for r in sent()[asked:]} == {"2026-11-16"}
    assert len(sent()) - asked == 6


def test_a_pair_with_too_few_days_pending_waits_for_a_later_run(
    serve: Serve, sent: Sent, destination: Destination[Any, Any], make_config: MakeConfig
) -> None:
    serve()
    config = make_config(history__min_days=3)
    history(destination, config, until=HISTORY_FIRST_DAY + timedelta(days=2))
    loaded = counts(destination)
    asked = len(sent())

    # One more day is pending for each of the 6 pairs, fewer than 3: nothing is asked for.
    waiting = history(destination, config, until=HISTORY_LAST_DAY)

    assert counts(destination) == loaded
    assert len(sent()) == asked
    assert (waiting.requests, waiting.waiting_pairs) == (0, 6)
    assert (waiting.remaining_requests, waiting.remaining_weighted_calls) == (0, 0.0)

    # An operator who wants the day now says so; the rest of the history is unchanged.
    forced = history(destination, config, until=HISTORY_LAST_DAY, min_days=1)

    assert forced.requests == 6
    assert forced.waiting_pairs == 0
    assert counts(destination) == HISTORY_COUNTS


def test_a_fresh_history_is_loaded_whatever_its_length_when_it_owes_enough(
    serve: Serve, destination: Destination[Any, Any], make_config: MakeConfig
) -> None:
    serve()

    report = history(destination, make_config(history__min_days=4))

    assert counts(destination) == HISTORY_COUNTS
    assert report.waiting_pairs == 0


def test_min_days_must_be_positive(destination: Destination[Any, Any], config_path: Path) -> None:
    with pytest.raises(ValueError, match="min_days must be at least 1"):
        history(destination, config_path, min_days=0)


def test_a_history_started_from_another_day_is_refused(
    serve: Serve, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()
    history(destination, config_path)

    with pytest.raises(
        pipeline.HistoryStateError, match=r"started from 2026-11-14, not 2026-11-15"
    ):
        history(destination, config_path, since=HISTORY_FIRST_DAY + timedelta(days=1))


def test_the_refusal_names_the_restart_tag(
    serve: Serve, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()
    history(destination, config_path)

    with pytest.raises(pipeline.HistoryStateError, match="tagged lagom/open-meteo-restart=true"):
        history(destination, config_path, since=HISTORY_FIRST_DAY + timedelta(days=1))


def test_a_restart_drops_every_table_and_the_progress_and_loads_from_the_new_day(
    serve: Serve, sent: Sent, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()
    history(destination, config_path)
    live(destination, config_path)
    restart_day = HISTORY_FIRST_DAY + timedelta(days=2)

    report = history(destination, config_path, since=restart_day, restart=True)

    # Only the days from the new start, in every history table; the forecast, which a live
    # run writes, is gone until the next one.
    two_days = {
        "open_meteo_cities": 2,
        "open_meteo_air_quality": 2 * 48,
        "open_meteo_previous_runs": 2 * 48,
        "open_meteo_era5": 2 * 48,
    }
    assert counts(destination) == two_days
    assert report.requests == 6
    assert query(
        destination, "select min(valid_at)::date::text from bronze.open_meteo_previous_runs"
    ) == [(restart_day.isoformat(),)]
    # The progress restarted too: the old start is refused now, and the new one resumes with
    # nothing to ask for.
    with pytest.raises(pipeline.HistoryStateError, match=f"started from {restart_day}"):
        history(destination, config_path)
    before = len(sent())
    resumed = history(destination, config_path, since=restart_day)
    assert (resumed.requests, len(sent())) == (0, before)
    assert counts(destination) == two_days


def test_a_restart_that_fails_before_its_first_load_leaves_the_lake_as_it_was(
    serve: Serve,
    requests_mock: rm.Mocker,
    destination: Destination[Any, Any],
    config_path: Path,
) -> None:
    serve()
    history(destination, config_path)
    requests_mock.get(
        rm.ANY,
        additional_matcher=lambda r: "previous-runs-api" in r.url,
        status_code=400,
        json={"error": True, "reason": "Cannot initialize WeatherVariable from invalid String"},
    )

    with pytest.raises(pipeline.OpenMeteoError, match="HTTP 400"):
        history(destination, config_path, since=HISTORY_FIRST_DAY + timedelta(days=2), restart=True)

    assert counts(destination) == HISTORY_COUNTS
    requests_mock.reset_mock()
    serve()
    assert history(destination, config_path).requests == 0  # the old progress stands


def test_a_history_response_for_another_window_is_rejected(
    serve: Serve, destination: Destination[Any, Any], config_path: Path
) -> None:
    def change(resource: str, city: str, body: dict[str, Any]) -> dict[str, Any]:
        shifted = load_fixture(f"{resource}_{city}") if resource == "era5" else body
        if resource == "era5":
            shifted["hourly"] = {k: v[24:72] for k, v in shifted["hourly"].items()}
            return shifted
        return body

    serve(change)

    with pytest.raises(pipeline.OpenMeteoError, match=r"era5.*first hour is 2026-11-15T00:00"):
        history(destination, config_path)


def test_a_naive_now_is_rejected(destination: Destination[Any, Any], config_path: Path) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        live(destination, config_path, now=datetime(2026, 11, 28, 20, 45))


def test_history_resources_must_be_known(
    destination: Destination[Any, Any], config_path: Path
) -> None:
    with pytest.raises(ValueError, match="resources must be distinct names"):
        history(destination, config_path, resources=["forecast"])


# ------------------------------------------------------------------- retries and errors


@pytest.fixture
def one_live_request(
    serve: Serve, destination: Destination[Any, Any], config_path: Path
) -> Callable[[], pipeline.RunReport]:
    def run() -> pipeline.RunReport:
        return live(destination, config_path, subset="staging", resources=["forecast"])

    return run


def test_a_spent_quota_is_retried_a_bounded_number_of_times_then_fails_naming_city_and_endpoint(
    requests_mock: rm.Mocker, one_live_request: Callable[[], pipeline.RunReport]
) -> None:
    requests_mock.get(
        rm.ANY,
        status_code=429,
        json={
            "error": True,
            "reason": "Daily API request limit exceeded. Please try again tomorrow.",
        },
    )

    with pytest.raises(pipeline.OpenMeteoError) as failure:
        one_live_request()

    assert len(requests_mock.request_history) == 4  # max_attempts, in all
    assert str(failure.value) == (
        "forecast (https://api.open-meteo.com/v1/forecast) for city 'delhi': HTTP 429 after "
        "4 attempts: Daily API request limit exceeded. Please try again tomorrow."
    )


def test_a_server_error_is_retried_and_a_later_success_loads(
    serve: Serve,
    requests_mock: rm.Mocker,
    destination: Destination[Any, Any],
    config_path: Path,
) -> None:
    serve()
    forecast = load_fixture("forecast_delhi")
    requests_mock.get(
        "https://api.open-meteo.com/v1/forecast",
        [{"status_code": 503, "text": "overloaded"}, {"status_code": 502, "text": "bad"}]
        + [{"json": forecast}],
    )

    report = live(destination, config_path, subset="staging", resources=["forecast"])

    assert len(requests_mock.request_history) == 3
    assert counts(destination)["open_meteo_forecast"] == 48
    # Retries are not counted: the weight is of the request, whatever it took to get through.
    assert report.requests == 1


def test_a_timeout_is_retried_and_then_fails_naming_city_and_endpoint(
    requests_mock: rm.Mocker, one_live_request: Callable[[], pipeline.RunReport]
) -> None:
    requests_mock.get(rm.ANY, exc=requests.exceptions.ConnectTimeout("no answer"))

    with pytest.raises(
        pipeline.OpenMeteoError, match=r"for city 'delhi': ConnectTimeout: no answer"
    ):
        one_live_request()

    assert len(requests_mock.request_history) == 4


def test_a_bad_request_is_not_retried_and_carries_the_apis_reason(
    requests_mock: rm.Mocker, one_live_request: Callable[[], pipeline.RunReport]
) -> None:
    requests_mock.get(
        rm.ANY,
        status_code=400,
        json={
            "error": True,
            "reason": "Data corrupted at path ''. Cannot initialize WeatherVariable",
        },
    )

    with pytest.raises(
        pipeline.OpenMeteoError, match=r"HTTP 400: Data corrupted at path"
    ) as failure:
        one_live_request()

    assert len(requests_mock.request_history) == 1
    assert "attempts" not in str(failure.value)


def test_an_error_that_is_not_json_is_reported_with_the_start_of_its_body(
    requests_mock: rm.Mocker, one_live_request: Callable[[], pipeline.RunReport]
) -> None:
    requests_mock.get(rm.ANY, status_code=403, text="<html>blocked</html>")

    with pytest.raises(pipeline.OpenMeteoError, match=r"HTTP 403: <html>blocked</html>"):
        one_live_request()


# ------------------------------------------------------------- the city table's columns


def _as_an_older_lake(m: pytest.MonkeyPatch) -> None:
    """Load as the code did before `koppen_class`: the lake's city table lacks it."""
    older = {k: v for k, v in pipeline.CITY_COLUMN_TYPES.items() if k != "koppen_class"}
    m.setattr(pipeline, "CITY_COLUMN_TYPES", older)
    as_row = pipeline.City.as_row
    m.setattr(
        pipeline.City,
        "as_row",
        lambda self: {k: v for k, v in as_row(self).items() if k != "koppen_class"},
    )


def test_a_city_column_added_in_the_code_rebuilds_the_city_table_alone(
    serve: Serve,
    destination: Destination[Any, Any],
    config_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    serve()
    with pytest.MonkeyPatch.context() as m:
        _as_an_older_lake(m)
        live(destination, config_path)
    first_issue = query(destination, "select count(*) from bronze.open_meteo_forecast")

    with caplog.at_level(logging.INFO, logger=pipeline.SOURCE_NAME):
        live(destination, config_path, now=NOW + timedelta(hours=2))

    assert "added ['koppen_class'], removed [], retyped []" in caplog.text
    assert query(
        destination, "select city_id, koppen_class from bronze.open_meteo_cities order by 1"
    ) == [("delhi", "BSh"), ("madrid", "BSk")]
    # The forecast table was not dropped: the first issue is still there beside the second.
    assert query(
        destination, "select count(distinct issued_at) from bronze.open_meteo_forecast"
    ) == [(2,)]
    assert first_issue == [(2 * 48,)]


def test_the_rebuild_keeps_the_history_progress(
    serve: Serve, sent: Sent, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()
    with pytest.MonkeyPatch.context() as m:
        _as_an_older_lake(m)
        first = history(destination, config_path, max_weighted_calls=11.0)

    second = history(destination, config_path)

    assert counts(destination) == HISTORY_COUNTS
    assert second.requests == 12 - first.requests
    windows = [(r["host"], r["latitude"], r["start_date"]) for r in sent()]
    assert len(windows) == len(set(windows)) == 12


def test_unchanged_city_columns_rebuild_nothing(
    serve: Serve,
    destination: Destination[Any, Any],
    config_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    serve()
    live(destination, config_path)

    with caplog.at_level(logging.INFO, logger=pipeline.SOURCE_NAME):
        live(destination, config_path, now=NOW + timedelta(hours=2))

    assert "rebuilding it" not in caplog.text


def test_a_city_row_with_an_undeclared_column_is_still_refused(
    serve: Serve, destination: Destination[Any, Any], config_path: Path
) -> None:
    serve()
    live(destination, config_path)
    as_row = pipeline.City.as_row

    with pytest.MonkeyPatch.context() as m:
        m.setattr(pipeline.City, "as_row", lambda self: {**as_row(self), "undeclared": "x"})
        with pytest.raises(Exception, match="undeclared"):
            live(destination, config_path, now=NOW + timedelta(hours=2))
