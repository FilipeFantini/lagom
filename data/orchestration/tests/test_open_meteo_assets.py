"""The Open-Meteo assets call the pipeline as the environment says, with the run's budget."""

from datetime import UTC, datetime
from typing import Any

import pytest
from dagster import AssetKey, Failure, MetadataValue, build_asset_context
from data.sources.open_meteo import assets

from lagom_orchestration.environment import ENVIRONMENT_VAR


def never_asked() -> bool:
    raise AssertionError("the lake was looked at")


@pytest.mark.parametrize("hour", range(24))
def test_air_quality_is_asked_for_only_at_its_two_hours_once_it_has_rows(hour: int) -> None:
    resources = assets.live_resources(datetime(2026, 11, 28, hour, 20, tzinfo=UTC), lambda: True)

    if hour in (10, 22):
        assert tuple(resources) == ("forecast", "air_quality")
    else:
        assert tuple(resources) == ("forecast",)


@pytest.mark.parametrize("hour", [0, 8, 9, 11, 23])
def test_air_quality_is_asked_for_at_any_hour_while_its_table_has_no_rows(hour: int) -> None:
    """The first live run of an environment: the models after it join a table that must exist."""
    resources = assets.live_resources(datetime(2026, 11, 28, hour, 20, tzinfo=UTC), lambda: False)

    assert tuple(resources) == ("forecast", "air_quality")


def test_the_lake_is_not_looked_at_in_an_air_quality_hour() -> None:
    resources = assets.live_resources(datetime(2026, 11, 28, 10, 20, tzinfo=UTC), never_asked)

    assert tuple(resources) == ("forecast", "air_quality")


def test_the_two_air_quality_hours_are_half_a_day_apart_and_on_the_schedule() -> None:
    first, second = assets.AIR_QUALITY_HOURS_UTC
    assert second - first == 12
    # The live schedule is `20 */2 * * *`: every even hour.
    assert first % 2 == 0 and second % 2 == 0


class _Report:
    def __init__(self, rows: dict[str, int], requests: int = 11) -> None:
        self.rows = rows
        self.requests = requests
        self.weighted_calls = 18.5
        self.remaining_requests = 40
        self.remaining_weighted_calls = 91.5
        self.waiting_pairs = 7


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    made: list[tuple[str, dict[str, Any]]] = []

    def live(destination: str, **kwargs: Any) -> _Report:
        made.append(("live", {"destination": destination, **kwargs}))
        rows = {"open_meteo_cities": 5, "open_meteo_forecast": 840}
        if "air_quality" in kwargs["resources"]:
            rows["open_meteo_air_quality"] = 600
        return _Report(rows)

    def history(destination: str, **kwargs: Any) -> _Report:
        made.append(("history", {"destination": destination, **kwargs}))
        rows = {
            "open_meteo_previous_runs": 5000,
            "open_meteo_air_quality": 900,
            "open_meteo_era5": 800,
        }
        return _Report(rows)

    monkeypatch.setattr(assets.pipeline, "run_live", live)
    monkeypatch.setattr(assets.pipeline, "run_history", history)
    monkeypatch.setattr(
        assets,
        "_watermarks",
        lambda report, columns: {
            table: MetadataValue.timestamp(datetime(2026, 11, 28, tzinfo=UTC))
            for table in columns
            if report.rows.get(f"open_meteo_{table}")
        },
    )
    return made


def _results(generator: Any) -> dict[AssetKey, dict[str, Any]]:
    return {result.asset_key: result.metadata for result in generator}


def test_a_live_run_in_staging_loads_the_staging_cities_at_an_ordinary_hour(
    monkeypatch: pytest.MonkeyPatch, calls: list[tuple[str, dict[str, Any]]]
) -> None:
    monkeypatch.setenv(ENVIRONMENT_VAR, "staging")
    monkeypatch.setattr(assets, "_now", lambda: datetime(2026, 11, 28, 8, 20, tzinfo=UTC))
    monkeypatch.setattr(assets, "_air_quality_loaded", lambda: True)

    results = _results(assets.open_meteo_live_bronze(build_asset_context()))

    assert calls == [
        (
            "live",
            {
                "destination": "ducklake",
                "now": datetime(2026, 11, 28, 8, 20, tzinfo=UTC),
                "subset": "staging",
                "resources": ("forecast",),
            },
        )
    ]
    # Every key is reported on every run: Dagster skips the models after an asset that
    # reports nothing, and the forecast's gold must follow each run. Air quality was not
    # asked for at this hour, and says so: no rows.
    assert set(results) == {
        AssetKey(["open_meteo", "cities"]),
        AssetKey(["open_meteo", "forecast"]),
        AssetKey(["open_meteo", "air_quality"]),
    }
    assert results[AssetKey(["open_meteo", "forecast"])]["rows_loaded"] == 840
    assert results[AssetKey(["open_meteo", "forecast"])]["rows"] == 840
    assert "watermark" in results[AssetKey(["open_meteo", "forecast"])]
    assert results[AssetKey(["open_meteo", "air_quality"])]["rows_loaded"] == 0
    assert "watermark" not in results[AssetKey(["open_meteo", "air_quality"])]


def test_a_live_run_in_prod_at_an_air_quality_hour_loads_all_cities_and_air_quality(
    monkeypatch: pytest.MonkeyPatch, calls: list[tuple[str, dict[str, Any]]]
) -> None:
    monkeypatch.setenv(ENVIRONMENT_VAR, "prod")
    monkeypatch.setattr(assets, "_now", lambda: datetime(2026, 11, 28, 10, 20, tzinfo=UTC))
    monkeypatch.setattr(assets, "_air_quality_loaded", never_asked)

    results = _results(assets.open_meteo_live_bronze(build_asset_context()))

    (_, call) = calls[0]
    assert call["subset"] == "all"
    assert call["resources"] == ("forecast", "air_quality")
    assert results[AssetKey(["open_meteo", "air_quality"])]["rows_loaded"] == 600


def test_the_first_live_run_of_an_environment_asks_for_air_quality_at_an_ordinary_hour(
    monkeypatch: pytest.MonkeyPatch, calls: list[tuple[str, dict[str, Any]]]
) -> None:
    monkeypatch.setenv(ENVIRONMENT_VAR, "staging")
    monkeypatch.setattr(assets, "_now", lambda: datetime(2026, 11, 28, 8, 20, tzinfo=UTC))
    monkeypatch.setattr(assets, "_air_quality_loaded", lambda: False)

    results = _results(assets.open_meteo_live_bronze(build_asset_context()))

    assert calls[0][1]["resources"] == ("forecast", "air_quality")
    assert results[AssetKey(["open_meteo", "air_quality"])]["rows_loaded"] == 600


def test_a_history_run_spends_the_daily_budget_and_reports_what_remains(
    monkeypatch: pytest.MonkeyPatch, calls: list[tuple[str, dict[str, Any]]]
) -> None:
    monkeypatch.setenv(ENVIRONMENT_VAR, "prod")

    results = _results(assets.open_meteo_history_bronze(build_asset_context()))

    ((kind, call),) = calls
    assert kind == "history"
    assert call["max_weighted_calls"] == 3_000
    assert call["subset"] == "all"
    assert set(results) == {
        AssetKey(["open_meteo", "previous_runs"]),
        AssetKey(["open_meteo", "era5"]),
    }
    era5 = results[AssetKey(["open_meteo", "era5"])]
    assert era5["remaining_weighted_calls"] == 91.5
    assert era5["waiting_pairs"] == 7
    assert era5["air_quality_rows_loaded"] == 900


@pytest.mark.parametrize(
    ("tags", "restart"),
    [
        ({}, False),
        ({"lagom/open-meteo-restart": "false"}, False),
        ({"lagom/open-meteo-restart": "yes"}, False),
        ({"lagom/open-meteo-restart": "true"}, True),
    ],
)
def test_only_a_history_run_tagged_for_it_restarts_the_history(
    monkeypatch: pytest.MonkeyPatch,
    calls: list[tuple[str, dict[str, Any]]],
    tags: dict[str, str],
    restart: bool,
) -> None:
    monkeypatch.setenv(ENVIRONMENT_VAR, "prod")

    _results(assets.open_meteo_history_bronze(build_asset_context(run_tags=tags)))

    ((_, call),) = calls
    assert call["restart"] is restart


def test_a_re_executed_restart_is_refused_before_it_drops_anything(
    monkeypatch: pytest.MonkeyPatch, calls: list[tuple[str, dict[str, Any]]]
) -> None:
    monkeypatch.setenv(ENVIRONMENT_VAR, "prod")
    tags = {"lagom/open-meteo-restart": "true", "dagster/parent_run_id": "a-failed-restart"}

    with pytest.raises(Failure, match="never re-executed"):
        _results(assets.open_meteo_history_bronze(build_asset_context(run_tags=tags)))

    assert calls == []


def test_a_re_executed_history_run_without_the_tag_still_runs(
    monkeypatch: pytest.MonkeyPatch, calls: list[tuple[str, dict[str, Any]]]
) -> None:
    monkeypatch.setenv(ENVIRONMENT_VAR, "prod")
    tags = {"dagster/parent_run_id": "a-failed-run"}

    _results(assets.open_meteo_history_bronze(build_asset_context(run_tags=tags)))

    ((_, call),) = calls
    assert call["restart"] is False


def test_the_restart_tag_is_the_one_the_pipeline_names_when_it_refuses_a_run() -> None:
    assert assets.RESTART_TAG == "lagom/open-meteo-restart"
    assert assets.pipeline.RESTART_TAG == assets.RESTART_TAG


def test_a_history_run_that_made_no_request_reports_nothing_so_the_models_are_not_rebuilt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENVIRONMENT_VAR, "staging")
    monkeypatch.setattr(
        assets.pipeline,
        "run_history",
        lambda destination, **kwargs: _Report({"open_meteo_cities": 5}, requests=0),
    )

    assert list(assets.open_meteo_history_bronze(build_asset_context())) == []


def test_a_history_run_that_loaded_only_one_resource_still_reports_both_keys(
    monkeypatch: pytest.MonkeyPatch, calls: list[tuple[str, dict[str, Any]]]
) -> None:
    """ERA5 is due a few days after the others: a run with ERA5 alone must rebuild the models.

    Dagster skips the step after an asset that reports nothing, so both keys are reported
    whenever any request was made.
    """
    monkeypatch.setenv(ENVIRONMENT_VAR, "staging")
    monkeypatch.setattr(
        assets.pipeline,
        "run_history",
        lambda destination, **kwargs: _Report({"open_meteo_era5": 100}, requests=3),
    )

    results = _results(assets.open_meteo_history_bronze(build_asset_context()))

    assert set(results) == {
        AssetKey(["open_meteo", "previous_runs"]),
        AssetKey(["open_meteo", "era5"]),
    }
    assert results[AssetKey(["open_meteo", "previous_runs"])]["rows_loaded"] == 0


def test_the_daily_budget_fits_the_free_tier() -> None:
    """Open-Meteo allows 10,000 a day and 300,000 a month, from both environments' IP.

    The steady load of both environments is about 5,675 a day (the source README's table,
    staging's 5 cities included); one history budget beside it stays under both limits, a
    month of it included. Only one environment backfills at a time (runbook, Watch the
    backfill): two budgets at once would not fit, so the rule is needed, not decorative.
    """
    steady_a_day = 5_675
    day = steady_a_day + assets.HISTORY_MAX_WEIGHTED_CALLS
    assert day < 10_000
    assert 30 * day < 300_000
    assert steady_a_day + 2 * assets.HISTORY_MAX_WEIGHTED_CALLS > 10_000


@pytest.mark.parametrize("value", [None, "production"])
def test_a_run_without_a_known_environment_fails_before_calling_the_pipeline(
    monkeypatch: pytest.MonkeyPatch, calls: list[tuple[str, dict[str, Any]]], value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv(ENVIRONMENT_VAR, raising=False)
    else:
        monkeypatch.setenv(ENVIRONMENT_VAR, value)

    with pytest.raises(RuntimeError, match=ENVIRONMENT_VAR):
        list(assets.open_meteo_live_bronze(build_asset_context()))
    with pytest.raises(RuntimeError, match=ENVIRONMENT_VAR):
        list(assets.open_meteo_history_bronze(build_asset_context()))

    assert calls == []


def test_both_runs_log_the_memory_peak_after_the_load(
    monkeypatch: pytest.MonkeyPatch, calls: list[tuple[str, dict[str, Any]]]
) -> None:
    """The Pod is gone an hour after the run: the log is where the peak is read later."""
    monkeypatch.setenv(ENVIRONMENT_VAR, "staging")
    monkeypatch.setattr(assets, "_now", lambda: datetime(2026, 11, 28, 8, 20, tzinfo=UTC))
    monkeypatch.setattr(assets, "_air_quality_loaded", lambda: True)
    logged: list[str] = []
    monkeypatch.setattr(
        assets, "log_memory_peak", lambda context: logged.append(f"after {calls[-1][0]}")
    )

    _results(assets.open_meteo_live_bronze(build_asset_context()))
    _results(assets.open_meteo_history_bronze(build_asset_context()))

    assert logged == ["after live", "after history"]


def test_a_history_run_that_made_no_request_still_logs_the_memory_peak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENVIRONMENT_VAR, "staging")
    monkeypatch.setattr(
        assets.pipeline,
        "run_history",
        lambda destination, **kwargs: _Report({"open_meteo_cities": 5}, requests=0),
    )
    logged: list[object] = []
    monkeypatch.setattr(assets, "log_memory_peak", logged.append)

    assert list(assets.open_meteo_history_bronze(build_asset_context())) == []
    assert len(logged) == 1
