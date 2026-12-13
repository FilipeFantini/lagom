"""Dagster assets for the Open-Meteo source (ADR-0057).

Two assets, one per job, over the five bronze tables the dbt source `open_meteo`
declares (their keys are `open_meteo/<table>`, so dagster-dbt draws silver and gold
downstream of them):

- `open_meteo_live_bronze` writes `cities`, `forecast` and, at two hours of the day,
  `air_quality`: the newest forecasts, every two hours.
- `open_meteo_history_bronze` writes `previous_runs` and `era5`, and also loads more
  `air_quality`: the past days, within a daily budget of weighted calls, which a
  backfill spends over weeks and the steady state barely touches.

(The names end in `_bronze` because a job and an op cannot share one, and the jobs are
`open_meteo_live` and `open_meteo_history`.)

One key has one producer in Dagster, and `air_quality` is written by both runs.
Its asset is the live one; the history run's rows for it are reported in its
metadata, `rows_loaded`.

Which cities a run loads, and so what it costs of Open-Meteo's quota, depends on
the environment (`lagom_orchestration/environment.py`). The pipeline module is
loaded from its file under a name of its own, as the USGS assets do.
"""

import importlib.util
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

from dagster import (
    AssetExecutionContext,
    AssetKey,
    AssetSpec,
    Failure,
    MaterializeResult,
    MetadataValue,
    multi_asset,
)
from lagom_orchestration.environment import open_meteo_policy
from lagom_orchestration.lake import _execute, _identifier, attach_lake, table_has_rows
from lagom_orchestration.memory import log_memory_peak
from lagom_orchestration.observability import STAGE_TAG

PIPELINE_PATH = Path(__file__).resolve().parents[1] / "ingestion" / "pipeline.py"

# Air quality comes from CAMS, which updates every 12 hours, so the live run asks for it
# twice a day, at these hours (UTC), 12 hours apart. CAMS publishes its run a few hours
# after its start time, and these hours are late enough in the half-day for the new run to
# have reached Open-Meteo: an assumption, checked in staging by the values changing
# between two fetches (runbook). The run asks for the forecast at every other hour of its
# schedule, which is `20 */2 * * *`, so both are even hours.
AIR_QUALITY_HOURS_UTC = (10, 22)

# Weighted calls one history run may spend (Open-Meteo allows 10,000 a day and 300,000 a
# month, shared by both environments and by the live runs, about 5,675 a day). 3,000 a day
# keeps the day under the limit and finishes the backfill from 2025-12-01, about 26,900 calls
# (README, "The call budget"), in about nine days; the month stays under 300,000. In steady
# state a week of history is about 1,000 calls, so the budget is a ceiling there, not a rate.
HISTORY_MAX_WEIGHTED_CALLS = 3_000

LIVE_GROUP = "open_meteo"
KINDS = {"dlt", "ducklake"}


def _load_pipeline() -> ModuleType:
    spec = importlib.util.spec_from_file_location("open_meteo_pipeline", PIPELINE_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load the Open-Meteo pipeline from {PIPELINE_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


pipeline = _load_pipeline()

# A run of the history job tagged with this set to "true" restarts the history from
# `history.since`: its first load drops every Open-Meteo table and dlt's progress first
# (pipeline.run_history, `restart`). The same tag makes the run's dbt build whole
# (lagom_orchestration/definitions.py, dbt_build_args), so gold loses the hours the restart
# dropped. No job or schedule sets it: it is for a run launched by hand (docs/runbook.md).
RESTART_TAG = pipeline.RESTART_TAG

# Dagster sets this tag on a re-executed run, which keeps its parent's tags. A re-executed
# restart would drop what the failed restart had already loaded, so it is refused.
PARENT_RUN_TAG = "dagster/parent_run_id"


def _now() -> datetime:
    return datetime.now(UTC)


def _air_quality_loaded() -> bool:
    """Whether the air-quality table holds a row yet, asked of the lake the run writes to."""
    settings = pipeline.load_config(pipeline.CONFIG_PATH)
    connection = attach_lake(read_only=True)
    try:
        return table_has_rows(
            connection, settings.dataset_name, settings.endpoints["air_quality"].table
        )
    finally:
        connection.close()


def live_resources(now: datetime, air_quality_loaded: Callable[[], bool]) -> Sequence[str]:
    """What a live run at `now` asks for: the forecast always, air quality at two hours a day.

    Air quality is also asked for while the table has no row. The models after a run join it,
    so a first run of an environment at any other hour would fail on a table that is not
    there; asking for it once costs 1.6 calls a city. The lake is looked at only outside the
    two hours, which is what the answer depends on.
    """
    if now.hour in AIR_QUALITY_HOURS_UTC or not air_quality_loaded():
        return ("forecast", "air_quality")
    return ("forecast",)


def _key(table: str) -> AssetKey:
    return AssetKey(["open_meteo", table])


def _metadata(report: Any, table: str, watermarks: dict[str, MetadataValue]) -> dict[str, Any]:
    rows = report.rows.get(f"open_meteo_{table}", 0)
    metadata = {
        "rows": rows,
        "rows_loaded": rows,
        "requests": report.requests,
        "weighted_calls": round(report.weighted_calls, 1),
    }
    if table in watermarks:
        metadata["watermark"] = watermarks[table]
    return metadata


def _watermarks(report: Any, columns: dict[str, str]) -> dict[str, MetadataValue]:
    loaded = {
        table: column for table, column in columns.items() if report.rows.get(f"open_meteo_{table}")
    }
    if not loaded:
        return {}
    settings = pipeline.load_config(pipeline.CONFIG_PATH)
    watermarks: dict[str, MetadataValue] = {}
    with closing(attach_lake(read_only=True)) as connection:
        for table, column in loaded.items():
            name = settings.endpoints[table].table
            relation = f"lake.{_identifier(settings.dataset_name)}.{_identifier(name)}"
            result = _execute(
                connection, f"SELECT epoch(max({_identifier(column)})) FROM {relation}"
            ).fetchone()
            if result is not None and result[0] is not None:
                watermarks[table] = MetadataValue.timestamp(result[0])
    return watermarks


@multi_asset(
    name="open_meteo_live_bronze",
    specs=[
        AssetSpec(
            _key("cities"),
            group_name=LIVE_GROUP,
            kinds=KINDS,
            tags={STAGE_TAG: "ingest"},
            description="The city list of the environment, replaced on every run (bronze).",
        ),
        AssetSpec(
            _key("forecast"),
            group_name=LIVE_GROUP,
            kinds=KINDS,
            tags={STAGE_TAG: "ingest"},
            description="The weather forecast as issued, hourly for 7 days (bronze).",
        ),
        AssetSpec(
            _key("air_quality"),
            group_name=LIVE_GROUP,
            kinds=KINDS,
            tags={STAGE_TAG: "ingest"},
            description="The newest air-quality forecast, hourly for 5 days (bronze).",
        ),
    ],
)
def open_meteo_live_bronze(context: AssetExecutionContext) -> Iterator[MaterializeResult[None]]:
    """Load the newest forecasts of the environment's cities into DuckLake.

    The destination is configured by dlt's environment variables
    (DESTINATION__DUCKLAKE__...), set on the run's Pod. A response that is not what
    the API documents, or a spent quota, raises and so fails the run.
    """
    policy = open_meteo_policy()
    now = _now()
    resources = live_resources(now, _air_quality_loaded)
    report = pipeline.run_live("ducklake", now=now, subset=policy.cities, resources=resources)
    context.log.info(
        f"loaded {sum(report.rows.values())} rows for {', '.join(resources)} "
        f"({report.requests} requests, {report.weighted_calls:.1f} weighted calls)"
    )
    watermarks = _watermarks(report, {"forecast": "issued_at", "air_quality": "fetched_at"})
    log_memory_peak(context)
    yield MaterializeResult(
        asset_key=_key("cities"), metadata=_metadata(report, "cities", watermarks)
    )
    yield MaterializeResult(
        asset_key=_key("forecast"), metadata=_metadata(report, "forecast", watermarks)
    )
    # Reported on every run, `rows_loaded` 0 outside the two air-quality hours: Dagster skips
    # the models after an asset that reports nothing, and the forecast's gold must be rebuilt
    # after every run. The table is as current as the 12-hour model behind it.
    yield MaterializeResult(
        asset_key=_key("air_quality"), metadata=_metadata(report, "air_quality", watermarks)
    )


@multi_asset(
    name="open_meteo_history_bronze",
    specs=[
        AssetSpec(
            _key("previous_runs"),
            group_name=LIVE_GROUP,
            kinds=KINDS,
            tags={STAGE_TAG: "ingest"},
            skippable=True,
            description="The weather model's own value for each past hour (bronze).",
        ),
        AssetSpec(
            _key("era5"),
            group_name=LIVE_GROUP,
            kinds=KINDS,
            tags={STAGE_TAG: "ingest"},
            skippable=True,
            description="The ERA5 reanalysis, an independent reference (bronze).",
        ),
    ],
)
def open_meteo_history_bronze(context: AssetExecutionContext) -> Iterator[MaterializeResult[None]]:
    """Load past days of the environment's cities, within the daily budget; the next run resumes.

    Previous runs, then air quality, then ERA5, in time order, so the lake holds the
    same days of each whenever the budget stops the run. The air-quality rows it loads
    belong to the live asset's key; they are reported here as `air_quality_rows_loaded`.

    A run tagged `RESTART_TAG` = "true" drops every Open-Meteo table and the history's
    progress first, and loads from `history.since` (docs/runbook.md, Restart the history).
    """
    policy = open_meteo_policy()
    # The run's tags, read through the op's context, which a test's directly invoked asset has too.
    run_tags = context.op_execution_context.run_tags
    restart = run_tags.get(RESTART_TAG) == "true"
    if restart and PARENT_RUN_TAG in run_tags:
        raise Failure(
            f"{RESTART_TAG}=true on a re-executed run: a restart is never re-executed, because "
            "it would drop what the failed restart already loaded. Launch the history job anew "
            "without the tag (docs/runbook.md, Restart the history)"
        )
    if restart:
        context.log.warning(
            f"{RESTART_TAG}=true: dropping every Open-Meteo table and the history's progress, "
            "then loading the history from history.since"
        )
    report = pipeline.run_history(
        "ducklake",
        now=_now(),
        subset=policy.cities,
        max_weighted_calls=HISTORY_MAX_WEIGHTED_CALLS,
        restart=restart,
    )
    context.log.info(
        f"loaded {sum(report.rows.values())} rows ({report.requests} requests, "
        f"{report.weighted_calls:.1f} of {HISTORY_MAX_WEIGHTED_CALLS} weighted calls); "
        f"air_quality rows: {report.rows.get('open_meteo_air_quality', 0)}"
    )
    # The backfill's progress: what the next runs still owe. Zero once it has caught up.
    context.log.info(
        f"remaining: {report.remaining_requests} requests, "
        f"{report.remaining_weighted_calls:.1f} weighted calls; "
        f"waiting for more days: {report.waiting_pairs} (resource, city) pairs"
    )
    watermarks = _watermarks(report, {"previous_runs": "valid_at", "era5": "valid_at"})
    log_memory_peak(context)
    metadata = {
        "remaining_requests": report.remaining_requests,
        "remaining_weighted_calls": round(report.remaining_weighted_calls, 1),
        "waiting_pairs": report.waiting_pairs,
        "air_quality_rows_loaded": report.rows.get("open_meteo_air_quality", 0),
    }
    # Both keys are reported after a load, or neither: Dagster skips the step after an asset
    # that reports nothing, and the models are to be rebuilt after any load, ERA5's or not.
    # A run in which every pair still waits for more days made no request and reports nothing,
    # so the models, which would only be rebuilt unchanged, are skipped.
    if report.requests == 0:
        context.log.info("no request made: the models are not rebuilt")
        return
    for table in ("previous_runs", "era5"):
        yield MaterializeResult(
            asset_key=_key(table), metadata={**_metadata(report, table, watermarks), **metadata}
        )
