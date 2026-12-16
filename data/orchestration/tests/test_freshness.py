"""The scheduled freshness step uses the warehouse's thresholds and the run-failure alarm."""

from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from shutil import copyfile

import pytest
from dagster import DagsterInstance, build_run_status_sensor_context, define_asset_job, job
from dagster_dbt import DbtCliResource
from requests_mock import Mocker

from lagom_orchestration.alarm import build_alarm_sensors
from lagom_orchestration.freshness import check_source_freshness
from lagom_orchestration.lake import attach_lake

WAREHOUSE = Path(__file__).resolve().parents[2] / "warehouse"
NOW = datetime(2026, 12, 5, 6, 50, tzinfo=UTC)
TELEGRAM = "https://api.telegram.org/bot1:test/sendMessage"


@job
def freshness_test() -> None:
    check_source_freshness()


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key, value in {
        "LAGOM_LAKE_CATALOG": f"ducklake:{tmp_path / 'catalog.ducklake'}",
        "LAGOM_LAKE_DATA_PATH": f"{tmp_path / 'data'}/",
        "LAGOM_LAKE_METADATA_SCHEMA": "main",
        "LAGOM_R2_ACCESS_KEY_ID": "test",
        "LAGOM_R2_SECRET_ACCESS_KEY": "test",
        "LAGOM_R2_ENDPOINT": "https://test.invalid",
        "TELEGRAM_BOT_TOKEN": "1:test",
        "TELEGRAM_CHAT_ID": "0",
    }.items():
        monkeypatch.setenv(key, value)
    project = tmp_path / "warehouse"
    sources = project / "models"
    macros = project / "macros"
    sources.mkdir(parents=True)
    macros.mkdir()
    copyfile(WAREHOUSE / "profiles.yml", project / "profiles.yml")
    (project / "dbt_project.yml").write_text(
        (WAREHOUSE / "dbt_project.yml").read_text()
        + "\ndispatch:\n  - macro_namespace: dbt\n    search_order: [lagom, dbt]\n"
    )
    copyfile(WAREHOUSE / "models/staging/usgs/_usgs__sources.yml", sources / "_usgs__sources.yml")
    # Inject a clock into dbt's real freshness SQL. The source YAML and all
    # of dbt's threshold and exit-status handling are the production ones.
    (macros / "clock.sql").write_text(
        "{% macro duckdb__collect_freshness(source, loaded_at_field, filter) %}\n"
        "{% call statement('collect_freshness', fetch_result=True, auto_begin=False) %}\n"
        "select max({{ loaded_at_field }}) as max_loaded_at, "
        f"TIMESTAMPTZ '{NOW.isoformat()}' as snapshotted_at "
        "from {{ source }} {% if filter %} where {{ filter }} {% endif %}\n"
        "{% endcall %}\n"
        "{{ return(load_result('collect_freshness')) }}\n"
        "{% endmacro %}\n"
    )
    return project


@pytest.mark.parametrize(
    ("hours", "status", "missing_verdicts"),
    [
        (12, "pass", False),
        (14, "warn", False),
        (26, "error", False),
        (None, "error", False),
        (12, "error", True),
    ],
)
def test_freshness_thresholds_and_alarm(
    project: Path,
    hours: int | None,
    status: str,
    missing_verdicts: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with closing(attach_lake()) as lake:
        lake.execute("CREATE SCHEMA lake.bronze")
        lake.execute("CREATE TABLE lake.bronze.usgs_events (properties__updated BIGINT)")
        if hours is None:
            message = "usgs.events: no source timestamp"
        else:
            newest = NOW - timedelta(hours=hours)
            lake.execute(
                "INSERT INTO lake.bronze.usgs_events VALUES (?)", [int(newest.timestamp() * 1000)]
            )
            message = f"usgs.events: {status}, newest at {newest.isoformat()} ({hours:.2f} h old)"

    if missing_verdicts:
        copyfile(
            WAREHOUSE / "models/marts/endurance/_endurance__sources.yml",
            project / "models/_endurance__sources.yml",
        )
        message = "endurance.endurance_verdict_by_issue: dbt returned no freshness result"

    dbt = DbtCliResource(project_dir=project, profiles_dir=project, target="lake_read_only")
    with DagsterInstance.ephemeral() as instance:
        result = freshness_test.execute_in_process(
            resources={"freshness_dbt": dbt}, instance=instance, raise_on_error=False
        )
        assert result.success == (status != "error")
        if status != "error":
            assert message in capsys.readouterr().err
            return

        context = build_run_status_sensor_context(
            sensor_name="run_failure_alarm",
            dagster_instance=instance,
            dagster_run=result.dagster_run,
            dagster_event=result.get_run_failure_event(),
        ).for_run_failure()
        failure_alarm, _ = build_alarm_sensors([define_asset_job("usgs")])
        with Mocker() as http:
            request = http.post(TELEGRAM, json={"ok": True})
            failure_alarm(context)
            assert request.call_count == 1
            assert message in request.last_request.json()["text"]


OPEN_METEO_SOURCES = WAREHOUSE / "models/staging/open_meteo/_open_meteo__sources.yml"
LOAD_TIME = "newest load (a load time, not an hour of data)"


@pytest.mark.parametrize(("days", "status"), [(8, "pass"), (10, "warn"), (17, "error")])
def test_the_history_sources_are_measured_by_when_dlt_loaded_them(
    project: Path, days: int, status: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Hours of data a year old, loaded `days` ago: the check asks whether the job loads.

    During a backfill the newest hour is months behind while the job loads every day; a
    check on `valid_at` failed every hour for that reason (issue #214).
    """
    copyfile(OPEN_METEO_SOURCES, project / "models/_open_meteo__sources.yml")
    fresh = NOW - timedelta(hours=1)
    loaded = NOW - timedelta(days=days)
    with closing(attach_lake()) as lake:
        lake.execute("CREATE SCHEMA lake.bronze")
        lake.execute("CREATE TABLE lake.bronze.usgs_events (properties__updated BIGINT)")
        lake.execute(
            "INSERT INTO lake.bronze.usgs_events VALUES (?)", [int(fresh.timestamp() * 1000)]
        )
        for table, column in (
            ("open_meteo_forecast", "issued_at"),
            ("open_meteo_air_quality", "fetched_at"),
        ):
            lake.execute(f"CREATE TABLE lake.bronze.{table} ({column} TIMESTAMPTZ)")
            lake.execute(f"INSERT INTO lake.bronze.{table} VALUES (?)", [fresh])
        for table in ("open_meteo_previous_runs", "open_meteo_era5"):
            lake.execute(
                f"CREATE TABLE lake.bronze.{table} (valid_at TIMESTAMPTZ, _dlt_load_id VARCHAR)"
            )
            # dlt's load id: the load's start in Unix seconds, as text with decimals.
            lake.execute(
                f"INSERT INTO lake.bronze.{table} VALUES (?, ?)",
                [datetime(2025, 12, 1, tzinfo=UTC), f"{loaded.timestamp():.6f}"],
            )

    dbt = DbtCliResource(project_dir=project, profiles_dir=project, target="lake_read_only")
    with DagsterInstance.ephemeral() as instance:
        result = freshness_test.execute_in_process(
            resources={"freshness_dbt": dbt}, instance=instance, raise_on_error=False
        )

    assert result.success == (status != "error")
    text = (
        capsys.readouterr().err
        if result.success
        else result.get_step_failure_events()[0].step_failure_data.error.message  # type: ignore[union-attr]
    )
    for source in ("open_meteo.previous_runs", "open_meteo.era5"):
        assert (
            f"{source}: {status}, {LOAD_TIME} at {loaded.isoformat()} ({days * 24:.2f} h old)"
            in text
        )
    # The other sources keep their own wording: their timestamp is not dlt's load.
    if result.success:
        assert f"open_meteo.forecast: pass, newest at {fresh.isoformat()}" in text
