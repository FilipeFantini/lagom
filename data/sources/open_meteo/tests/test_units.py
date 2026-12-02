"""The parts that need no pipeline: weights, pacing, parsing, planning and the city list."""

import csv
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

import pipeline
from conftest import CITIES_FIXTURE, load_fixture

CITIES = pipeline.load_cities(pipeline.CITIES_PATH)
SETTINGS = pipeline.load_config(pipeline.CONFIG_PATH)


# ------------------------------------------------------------------ weight and pacing


@pytest.mark.parametrize(
    ("variables", "days", "expected"),
    [
        (15, 14, 1.5),  # published example: 2 weeks, 15 variables
        (15, 28, 3.0),  # published example: 4 weeks
        (10, 14, 1.0),  # the page's calculator default: 1.0 call
        (1, 1, 1.0),  # never less than one call
        (17, 7, 1.7),  # the weather forecast
        (16, 5, 1.6),  # air quality
        (52, 14, 5.2),  # previous runs: 17 + 5 x 7 variables
    ],
)
def test_weighted_calls_reproduce_the_published_examples(
    variables: int, days: int, expected: float
) -> None:
    assert pipeline.weighted_calls(variables, days) == pytest.approx(expected)


def test_previous_runs_request_has_52_variables() -> None:
    endpoint = SETTINGS.endpoints["previous_runs"]

    assert len(endpoint.variables) == 17
    assert len(endpoint.requested_variables) == 52
    assert endpoint.requested_variables[17] == "temperature_2m_previous_day1"
    assert endpoint.requested_variables[-1] == "wind_gusts_10m_previous_day7"
    assert len(SETTINGS.endpoints["era5"].variables) == 16
    assert "uv_index" not in SETTINGS.endpoints["era5"].variables
    assert len(SETTINGS.endpoints["air_quality"].variables) == 16


def test_pacer_spaces_requests_by_their_weight() -> None:
    clock = [100.0]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        clock[0] += seconds

    pacer = pipeline.Pacer(300, sleep=sleep, clock=lambda: clock[0])  # 0.2 s per weighted call

    pacer.wait(1.7)  # the first request starts at once
    pacer.wait(1.7)
    clock[0] += 5  # a slow request: the next one is already due
    pacer.wait(5.2)
    pacer.wait(1.0)

    assert slept == pytest.approx([0.34, 1.04])


# ------------------------------------------------------------------------------ parsing


def hourly_body(**changes: Any) -> dict[str, Any]:
    body = load_fixture("forecast_delhi")
    for key, value in changes.items():
        body[key] = value
    return body


def parse(body: Any, **kwargs: Any) -> pipeline.Hourly:
    endpoint = SETTINGS.endpoints["forecast"]
    return pipeline.parse_hourly(
        body,
        endpoint.requested_variables,
        where="forecast for city 'delhi'",
        required_variable="temperature_2m",
        **kwargs,
    )


def test_a_recorded_response_parses() -> None:
    hourly = parse(hourly_body(), hours=48, first=datetime(2026, 11, 28, tzinfo=UTC))

    assert len(hourly.times) == 48
    assert hourly.times[0] == datetime(2026, 11, 28, 0, 0, tzinfo=UTC)
    assert hourly.times[-1] == datetime(2026, 11, 29, 23, 0, tzinfo=UTC)
    assert set(hourly.values) == set(SETTINGS.endpoints["forecast"].requested_variables)


def test_a_response_not_in_utc_is_rejected() -> None:
    with pytest.raises(pipeline.OpenMeteoError, match=r"utc_offset_seconds is 19800"):
        parse(hourly_body(utc_offset_seconds=19800))


def test_ragged_arrays_are_rejected() -> None:
    body = hourly_body()
    body["hourly"]["wind_speed_10m"] = body["hourly"]["wind_speed_10m"][:-1]

    with pytest.raises(pipeline.OpenMeteoError, match=r"'wind_speed_10m' has length 47"):
        parse(body)


def test_a_missing_or_an_unexpected_variable_is_rejected() -> None:
    missing = hourly_body()
    del missing["hourly"]["uv_index"]
    extra = hourly_body()
    extra["hourly"]["snowfall"] = [0.0] * 48

    with pytest.raises(pipeline.OpenMeteoError, match=r"missing \['uv_index'\]"):
        parse(missing)
    with pytest.raises(pipeline.OpenMeteoError, match=r"unexpected \['snowfall'\]"):
        parse(extra)


@pytest.mark.parametrize("value", ["12.5", True, float("nan"), [1]])
def test_a_value_that_is_not_a_number_is_rejected(value: Any) -> None:
    body = hourly_body()
    body["hourly"]["temperature_2m"][3] = value

    with pytest.raises(pipeline.OpenMeteoError, match=r"'temperature_2m' at .* not a number"):
        parse(body)


def test_nulls_are_kept_as_nulls() -> None:
    body = hourly_body()
    body["hourly"]["dew_point_2m"][5] = None

    assert parse(body).values["dew_point_2m"][5] is None


def test_a_window_with_no_value_of_the_required_variable_is_rejected() -> None:
    body = hourly_body()
    body["hourly"]["temperature_2m"] = [None] * 48

    with pytest.raises(pipeline.OpenMeteoError, match=r"'temperature_2m' is null for the whole"):
        parse(body)


def test_hours_that_skip_are_rejected() -> None:
    body = hourly_body()
    body["hourly"]["time"][10] = "2026-11-28T12:00"

    with pytest.raises(pipeline.OpenMeteoError, match=r"not consecutive at index 10"):
        parse(body)


def test_the_wrong_number_of_hours_or_first_hour_is_rejected() -> None:
    with pytest.raises(pipeline.OpenMeteoError, match=r"48 hours returned, 72 expected"):
        parse(hourly_body(), hours=72)
    with pytest.raises(pipeline.OpenMeteoError, match=r"first hour is 2026-11-28T00:00, expected"):
        parse(hourly_body(), first=datetime(2026, 11, 27, tzinfo=UTC))


def test_an_error_body_is_rejected_with_its_reason() -> None:
    body = {"error": True, "reason": "Parameter 'hourly' is invalid"}

    with pytest.raises(pipeline.OpenMeteoError, match=r"Parameter 'hourly' is invalid"):
        parse(body)


def test_previous_runs_rows_are_long_with_the_core_variables_at_lead_one_to_seven() -> None:
    endpoint = SETTINGS.endpoints["previous_runs"]
    city = CITIES[0]
    hourly = pipeline.parse_hourly(
        load_fixture("previous_runs_delhi"),
        endpoint.requested_variables,
        where="previous_runs for city 'delhi'",
        required_variable="temperature_2m",
    )

    rows = pipeline.previous_runs_rows(city, hourly, endpoint)

    assert len(rows) == 96 * 8
    day0 = [r for r in rows if r["lead_day"] == 0]
    lead3 = [r for r in rows if r["lead_day"] == 3]
    assert len(day0) == len(lead3) == 96
    assert set(day0[0]) == {"city_id", "valid_at", "lead_day", *endpoint.variables}
    assert set(lead3[0]) == {"city_id", "valid_at", "lead_day", *endpoint.lead_variables}
    assert lead3[0]["wind_gusts_10m"] == hourly.values["wind_gusts_10m_previous_day3"][0]
    assert day0[0]["wind_gusts_10m"] == hourly.values["wind_gusts_10m"][0]


# ------------------------------------------------------------------------------ planning


def plan(through: dict[tuple[str, str], date] | None = None, **kwargs: Any) -> list[pipeline.Task]:
    through = through or {}
    ends = {
        "previous_runs": date(2026, 11, 27),
        "air_quality": date(2026, 11, 27),
        "era5": date(2026, 11, 23),
    }
    options: dict[str, Any] = {
        "resources": pipeline.HISTORY_RESOURCES,
        "cities": CITIES[:2],
        "since": date(2026, 11, 14),
        "ends": ends,
        "chunk_days": 14,
        "min_days": 1,
    }
    options.update(kwargs)
    options["through"] = lambda name, city_id: through.get((name, city_id), options["since"])
    return list(pipeline.plan_history(**options))


def test_a_plan_walks_chunks_in_time_order_then_resources_then_cities() -> None:
    tasks = plan()

    assert [(t.resource, t.city.city_id, t.start, t.end) for t in tasks] == [
        (name, city, date(2026, 11, 14), end)
        for name, end in (
            ("previous_runs", date(2026, 11, 27)),
            ("air_quality", date(2026, 11, 27)),
            ("era5", date(2026, 11, 23)),
        )
        for city in (CITIES[0].city_id, CITIES[1].city_id)
    ]


def test_a_plan_resumes_from_the_first_day_not_loaded() -> None:
    first = CITIES[0].city_id
    tasks = plan({("era5", first): date(2026, 11, 20)}, chunk_days=5)

    era5 = [(t.city.city_id, t.start, t.end) for t in tasks if t.resource == "era5"]
    # Chunks from 11-14: 14-18, 19-23. The first city has loaded through 11-19.
    assert (first, date(2026, 11, 14), date(2026, 11, 18)) not in era5
    assert (first, date(2026, 11, 20), date(2026, 11, 23)) in era5
    assert (CITIES[1].city_id, date(2026, 11, 14), date(2026, 11, 18)) in era5


def test_a_plan_never_asks_for_a_window_that_ends_before_it_starts() -> None:
    """Later batches resume pairs at different days: a pair past a chunk has nothing in it.

    Found at prod size: a second batch reached a city its first batch had loaded through the
    first chunk, and asked for 2024-02-15..2024-02-14.
    """
    ends = {name: date(2026, 12, 31) for name in pipeline.HISTORY_RESOURCES}
    first = CITIES[0].city_id
    for loaded_through in (date(2026, 11, 15), date(2026, 11, 28), date(2026, 12, 1)):
        through = {(name, first): loaded_through for name in pipeline.HISTORY_RESOURCES}

        tasks = plan(through, ends=ends, min_days=1)

        assert tasks
        assert all(task.start <= task.end for task in tasks), loaded_through
        mine = [(t.start, t.end) for t in tasks if t.city.city_id == first and t.resource == "era5"]
        assert mine[0][0] == loaded_through
        assert all(a[1] < b[0] for a, b in zip(mine, mine[1:], strict=False))


def test_a_plan_of_a_finished_history_is_empty() -> None:
    done = {
        (name, city.city_id): date(2026, 11, 28)
        for name in pipeline.HISTORY_RESOURCES
        for city in CITIES[:2]
    }

    assert plan(done) == []


def test_a_pair_with_fewer_days_pending_than_min_days_waits() -> None:
    first, second = CITIES[0].city_id, CITIES[1].city_id
    # previous_runs ends 11-27: the first city has 6 days pending (11-22..11-27), the second 7.
    through = {
        ("previous_runs", first): date(2026, 11, 22),
        ("previous_runs", second): date(2026, 11, 21),
    }
    done = {
        (name, city): date(2026, 11, 28)
        for name in ("air_quality", "era5")
        for city in (first, second)
    }

    tasks = plan({**done, **through}, min_days=7)

    assert [(t.resource, t.city.city_id, t.start, t.end) for t in tasks] == [
        ("previous_runs", second, date(2026, 11, 21), date(2026, 11, 27))
    ]
    assert plan({**done, **through}, min_days=6)[0].city.city_id == first


def test_a_backfill_is_never_held_back_by_min_days_not_even_its_last_days() -> None:
    # 20 days owed from 11-01 to 11-20: a chunk of 14 days, then 6, below the minimum of 7.
    ends = {name: date(2026, 11, 20) for name in pipeline.HISTORY_RESOURCES}

    tasks = plan(min_days=7, since=date(2026, 11, 1), ends=ends)

    one = [(t.start, t.end) for t in tasks if t.resource == "era5" and t.city == CITIES[0]]
    assert one == [
        (date(2026, 11, 1), date(2026, 11, 14)),
        (date(2026, 11, 15), date(2026, 11, 20)),
    ]


def test_a_window_that_fits_one_request_is_not_cut_at_a_chunk_boundary() -> None:
    # Chunks from 11-14 end on 11-27. A week from 11-24 to 11-30 would be two requests
    # of 4 and 3 days, at the full price each; it is one.
    ends = {name: date(2026, 11, 30) for name in pipeline.HISTORY_RESOURCES}

    tasks = plan(
        {("previous_runs", CITIES[0].city_id): date(2026, 11, 24)},
        min_days=7,
        ends=ends,
        resources=["previous_runs"],
        cities=CITIES[:1],
    )

    assert [(t.start, t.end) for t in tasks] == [(date(2026, 11, 24), date(2026, 11, 30))]


def test_a_longer_window_is_still_cut_into_chunks_of_at_most_chunk_days() -> None:
    ends = {name: date(2026, 12, 31) for name in pipeline.HISTORY_RESOURCES}

    tasks = plan(ends=ends, resources=["era5"], cities=CITIES[:1])

    assert all((t.end - t.start).days + 1 <= 14 for t in tasks)
    assert [(t.start, t.end) for t in tasks][:2] == [
        (date(2026, 11, 14), date(2026, 11, 27)),
        (date(2026, 11, 28), date(2026, 12, 11)),
    ]
    assert tasks[-1].end == date(2026, 12, 31)


def test_ends_are_yesterday_and_era5s_delay_behind_today() -> None:
    now = datetime(2026, 11, 28, 20, 45, tzinfo=UTC)

    assert pipeline.settled_ends(SETTINGS, now, None) == {
        "previous_runs": date(2026, 11, 27),
        "air_quality": date(2026, 11, 27),
        "era5": date(2026, 11, 23),
    }
    assert pipeline.settled_ends(SETTINGS, now, date(2026, 11, 20))["previous_runs"] == date(
        2026, 11, 20
    )
    # `until` can only shorten what has settled, never extend it.
    assert pipeline.settled_ends(SETTINGS, now, date(2026, 12, 31))["era5"] == date(2026, 11, 23)


# ------------------------------------------------------------------------------- cities


def test_the_committed_city_list_is_varied() -> None:
    cities = CITIES

    assert 195 <= len(cities) <= 210
    assert len({c.city_id for c in cities}) == len(cities)
    assert len({(c.latitude, c.longitude) for c in cities}) == len(cities)
    assert {c.continent for c in cities} == pipeline.CONTINENTS
    assert sum(c.in_staging for c in cities) == 5
    assert sum(c.latitude < -10 for c in cities) >= 25  # the southern hemisphere
    assert sum(c.latitude > 60 for c in cities) >= 8  # subarctic and Arctic
    assert min(c.latitude for c in cities) < -50
    assert sum(abs(c.latitude) < 10 for c in cities) >= 20  # the tropics
    assert sum(c.elevation_m > 2000 for c in cities) >= 10
    assert sum(c.elevation_m < 20 for c in cities) >= 20  # sea level
    assert max(c.elevation_m for c in cities) > 3500
    assert len({c.country_code for c in cities}) >= 90
    # Every group of the Köppen-Geiger system (A tropical to E polar), 14 or more classes.
    assert {c.koppen_class[0] for c in cities} == set("ABCDE")
    assert len({c.koppen_class for c in cities}) >= 14


def test_the_staging_cities_contrast() -> None:
    staging = {c.city_id: c for c in pipeline.select_cities(CITIES, "staging")}

    assert set(staging) == {"delhi", "la_paz", "singapore", "madrid", "fairbanks"}
    assert staging["la_paz"].elevation_m > 3000
    assert staging["singapore"].elevation_m < 50
    assert staging["fairbanks"].latitude > 60
    assert staging["la_paz"].latitude < 0 < staging["delhi"].latitude


def test_subsets() -> None:
    assert pipeline.select_cities(CITIES, "all") == CITIES
    with pytest.raises(ValueError, match="subset must be"):
        pipeline.select_cities(CITIES, "some")  # type: ignore[arg-type]


def write_cities(path: Path, edit: Callable[[list[dict[str, str]]], None]) -> Path:
    with CITIES_FIXTURE.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    edit(rows)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=pipeline.CITY_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return path


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda rows: rows[1].update(city_id="delhi"), "duplicate city_id"),
        (lambda rows: rows[0].update(city_id="New Delhi"), "not a lowercase slug"),
        (lambda rows: rows[0].update(in_staging="yes"), "malformed row"),
        (lambda rows: rows[0].update(latitude="91"), "coordinates out of range"),
        (lambda rows: rows[0].update(latitude="north"), "malformed row"),
        (lambda rows: rows[0].update(continent="Atlantis"), "unknown continent"),
        (lambda rows: rows[0].update(country_code="IND"), "not ISO 3166-1 alpha-2"),
        (lambda rows: rows[0].update(selection_note=""), "empty field"),
        (lambda rows: rows[0].update(koppen_class="Xx"), "unknown Koppen class 'Xx'"),
        (lambda rows: rows[0].update(koppen_class=""), "unknown Koppen class ''"),
    ],
)
def test_a_malformed_city_list_fails_naming_the_problem(
    tmp_path: Path, edit: Callable[[list[dict[str, str]]], None], message: str
) -> None:
    path = write_cities(tmp_path / "cities.csv", edit)

    with pytest.raises(pipeline.ConfigError, match=message):
        pipeline.load_cities(path)


def test_a_city_list_with_another_header_fails(tmp_path: Path) -> None:
    path = tmp_path / "cities.csv"
    path.write_text("city_id,name\ndelhi,Delhi\n")

    with pytest.raises(pipeline.ConfigError, match="header must be"):
        pipeline.load_cities(path)


# ------------------------------------------------------------------------------- config


def test_the_config_rejects_a_chunk_longer_than_fourteen_days(
    make_config: Callable[..., Path],
) -> None:
    with pytest.raises(pipeline.ConfigError, match=r"chunk_days: at most 14"):
        pipeline.load_config(make_config(history__chunk_days=15))


def test_the_config_rejects_a_required_variable_that_is_not_requested(
    make_config: Callable[..., Path],
) -> None:
    with pytest.raises(pipeline.ConfigError, match=r"required_variable: 'uv_index'"):
        pipeline.load_config(make_config(resources__era5__required_variable="uv_index"))
