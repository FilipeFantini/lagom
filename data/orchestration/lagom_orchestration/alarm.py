"""Dagster reports to the operator's Telegram chat (ADR-0062, amending ADR-0033).

Two sensors, both running in the code server, with no run Pod:

- after any failed run in this code location, a message at once with the job,
  the run ID and the error, so the message says why;
- once a day, after SUMMARY_HOUR UTC, a summary of the last 24 hours: each
  job's successes and failures, and the jobs with no success, named first.

Healthchecks.io is no longer called from here: it watches the platform through
Grafana's Watchdog rule (ADR-0062, decision 1).

The bot's token is a secret, read with the chat's ID when the code location
loads (telegram.credentials): a code location without them does not load.
The failure text is the job, the run and the error, with credentials removed.
DuckDB repeats the catalog string when the lake fails to attach. The jobs keep
the password out of it (definitions.py); the removal here is the second defence.
"""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from dagster import (
    DagsterRunStatus,
    DefaultSensorStatus,
    JobDefinition,
    RunFailureSensorContext,
    RunsFilter,
    SensorDefinition,
    SensorEvaluationContext,
    SkipReason,
    run_failure_sensor,
    sensor,
)

# define_asset_job returns this type; dagster does not export it at the top level.
from dagster._core.definitions.unresolved_asset_job_definition import UnresolvedAssetJobDefinition

from lagom_orchestration.redact import redact_secrets
from lagom_orchestration.run_summary import FinishedRun, summarize
from lagom_orchestration.telegram import credentials, send_message

# Any job a sensor can name: an asset job before resolution, a job definition after.
JobLike = UnresolvedAssetJobDefinition | JobDefinition

# 21:00 UTC is 18:00 in Brasília: after the day's runs, before the evening.
SUMMARY_HOUR = 21
# The summary sensor wakes every 15 minutes; its cursor, the date last sent,
# keeps it to one message a day.
SUMMARY_INTERVAL_SECONDS = 900
WINDOW = timedelta(hours=24)


def failure_report(context: RunFailureSensorContext) -> str:
    """What the e-mail says: the job, the run ID, and why the run failed."""
    run = context.dagster_run
    lines = [
        f"job: {run.job_name}",
        f"run: {run.run_id}",
        f"message: {context.failure_event.message}",
    ]
    for event in context.get_step_failure_events():
        error = event.step_failure_data.error
        if error is not None:
            lines.append(f"step {event.step_key} failed:\n{error.to_string()}")
    return redact_secrets("\n".join(lines))


def build_alarm_sensors(jobs: Sequence[JobLike]) -> list[SensorDefinition]:
    """The two sensors. The bot's credentials are read now: without them nothing loads."""
    token, chat_id = credentials()
    names = [job.name for job in jobs]

    @run_failure_sensor(name="run_failure_alarm", default_status=DefaultSensorStatus.RUNNING)
    def run_failure_alarm(context: RunFailureSensorContext) -> None:
        send_message(token, chat_id, "Lagom: a run failed\n\n" + failure_report(context))

    @sensor(
        name="daily_run_summary",
        minimum_interval_seconds=SUMMARY_INTERVAL_SECONDS,
        default_status=DefaultSensorStatus.RUNNING,
    )
    def daily_run_summary(context: SensorEvaluationContext) -> SkipReason | None:
        now = datetime.now(UTC)
        today = now.date().isoformat()
        if now.hour < SUMMARY_HOUR:
            return SkipReason(f"the summary is sent after {SUMMARY_HOUR}:00 UTC")
        if context.cursor == today:
            return SkipReason(f"the summary of {today} was sent")
        send_message(token, chat_id, run_summary_text(context, names, now))
        context.update_cursor(today)
        return None

    return [run_failure_alarm, daily_run_summary]


def run_summary_text(context: SensorEvaluationContext, names: list[str], now: datetime) -> str:
    """The summary of the runs that finished in the 24 hours before `now`."""
    instance = context.instance
    finished = instance.get_run_records(
        filters=RunsFilter(
            statuses=[DagsterRunStatus.SUCCESS, DagsterRunStatus.FAILURE],
            updated_after=now - WINDOW,
        )
    )
    runs = [
        FinishedRun(
            job=record.dagster_run.job_name,
            succeeded=record.dagster_run.status == DagsterRunStatus.SUCCESS,
            ended_at=datetime.fromtimestamp(record.end_time, UTC),
        )
        for record in finished
        if record.end_time is not None
    ]
    last_success: dict[str, datetime] = {}
    for name in names:
        newest = instance.get_run_records(
            filters=RunsFilter(job_name=name, statuses=[DagsterRunStatus.SUCCESS]), limit=1
        )
        if newest and newest[0].end_time is not None:
            last_success[name] = datetime.fromtimestamp(newest[0].end_time, UTC)
    return summarize(names, runs, last_success, now)
