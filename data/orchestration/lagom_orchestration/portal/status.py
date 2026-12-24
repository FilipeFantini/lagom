"""Read what the portal says about the platform from Dagster's instance (ADR-0063, ADR-0066).

Counts, times and success or failure only: no error text, no log and no configuration reaches a
public page (ADR-0056, decision 4).
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from dagster import (
    AssetCheckKey,
    AssetCheckSeverity,
    AssetKey,
    DagsterInstance,
    DagsterRunStatus,
    RunsFilter,
)
from dagster._core.storage.asset_check_execution_record import (
    AssetCheckExecutionRecord,
    AssetCheckExecutionRecordStatus,
)

RECENT_RUNS = 14
FINISHED = [DagsterRunStatus.SUCCESS, DagsterRunStatus.FAILURE, DagsterRunStatus.CANCELED]


@dataclass(frozen=True)
class JobHealth:
    """A job's last finished runs, oldest first, and when and how fast it last succeeded."""

    recent: tuple[str, ...] = ()
    last_success: datetime | None = None
    seconds: float | None = None


@dataclass(frozen=True)
class TableState:
    """What the last build of a table measured."""

    rows: int | None = None
    newest: datetime | None = None


@dataclass(frozen=True)
class Checks:
    """The automatic checks that have run, and how many passed or only warned the last time."""

    total: int = 0
    passed: int = 0
    warned: int = 0


@dataclass(frozen=True)
class Status:
    jobs: Mapping[str, JobHealth]
    tables: Mapping[str, TableState]
    checks: Checks


def job_health(instance: DagsterInstance, jobs: Iterable[str]) -> dict[str, JobHealth]:
    health = {}
    for job in jobs:
        recent = instance.get_run_records(
            RunsFilter(job_name=job, statuses=FINISHED), limit=RECENT_RUNS
        )
        success = instance.get_run_records(
            RunsFilter(job_name=job, statuses=[DagsterRunStatus.SUCCESS]), limit=1
        )
        end = success[0].end_time if success else None
        start = success[0].start_time if success else None
        health[job] = JobHealth(
            recent=tuple(record.dagster_run.status.value for record in reversed(recent)),
            last_success=datetime.fromtimestamp(end, UTC) if end is not None else None,
            seconds=end - start if end is not None and start is not None else None,
        )
    return health


def table_states(instance: DagsterInstance, tables: Iterable[str]) -> dict[str, TableState]:
    """The `rows` and `watermark` each gold table's last build recorded (docs/data.md)."""
    states = {}
    for table in tables:
        event = instance.get_latest_materialization_event(AssetKey(["gold", table]))
        found = (
            event.asset_materialization.metadata if event and event.asset_materialization else {}
        )
        rows, newest = found.get("rows"), found.get("watermark")
        states[table] = TableState(
            rows=int(str(rows.value)) if rows is not None else None,
            newest=(
                datetime.fromtimestamp(float(str(newest.value)), UTC)
                if newest is not None
                else None
            ),
        )
    return states


def _only_warned(record: AssetCheckExecutionRecord) -> bool:
    evaluation = record.event.asset_check_evaluation if record.event else None
    return evaluation is not None and evaluation.severity is AssetCheckSeverity.WARN


def check_counts(instance: DagsterInstance, keys: Iterable[AssetCheckKey]) -> Checks:
    """How many checks have a result, how many of those passed, and how many only warned."""
    latest = instance.event_log_storage.get_latest_asset_check_execution_by_key(list(keys)).values()
    passed = [r for r in latest if r.status is AssetCheckExecutionRecordStatus.SUCCEEDED]
    failed = [r for r in latest if r.status is AssetCheckExecutionRecordStatus.FAILED]
    return Checks(
        total=len(passed) + len(failed),
        passed=len(passed),
        warned=sum(_only_warned(record) for record in failed),
    )


def cron_words(cron: str) -> str:
    """A schedule in words, for the four shapes the jobs use. Another shape is an error."""
    if match := re.fullmatch(r"(\d+) (\d+(?:,\d+)*) \* \* \*", cron):
        times = [f"{int(hour):02}:{int(match[1]):02}" for hour in match[2].split(",")]
        return f"every day at {' and '.join(times)} UTC"
    if match := re.fullmatch(r"\d+ \*/(\d+) \* \* \*", cron):
        return f"every {match[1]} hours"
    if re.fullmatch(r"\d+ \* \* \* \*", cron):
        return "every hour"
    raise ValueError(f"no words for the schedule {cron!r}: add its shape to cron_words")
