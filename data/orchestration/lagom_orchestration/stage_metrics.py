"""Each finished run's results, pushed to VictoriaMetrics (ADR-0059, decision 7).

A sensor in the code server, with no run Pod, reads what Dagster recorded about the runs that
finished since the last push and sends one sample per run, step, asset and asset check, with the
run's end as the sample's time. Everything comes from the run's tags and events and from the
stage tags of its assets, never from a source's name, so a new project appears by itself. The
names, labels and values are the contract in docs/data.md. The run's ID is never a label: each
run would add series of its own, without bound.

The cursor is the update time of the last run sent, and it moves only once VictoriaMetrics took
the samples: a push that fails fails the tick, and the next tick sends the same runs. Sending a
run twice changes nothing, since the samples have the same labels, time and values.
"""

import os
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import requests
from dagster import (
    AssetCheckSeverity,
    AssetKey,
    DagsterEventType,
    DagsterInstance,
    DagsterRunStatus,
    DefaultSensorStatus,
    JobDefinition,
    RepositoryDefinition,
    RunRecord,
    RunsFilter,
    SensorDefinition,
    SensorEvaluationContext,
    SkipReason,
    sensor,
)
from dagster._core.definitions.assets.graph.asset_graph import AssetGraph
from dagster._core.definitions.dependency import NodeHandle
from dagster._core.execution.stats import StepEventStatus

from lagom_orchestration.environment import ENVIRONMENT_VAR
from lagom_orchestration.observability import PROJECT_TAG, STAGE_TAG

URL_VAR = "VICTORIAMETRICS_URL"
IMPORT_PATH = "/api/v1/import/prometheus"
FINISHED = [DagsterRunStatus.SUCCESS, DagsterRunStatus.FAILURE, DagsterRunStatus.CANCELED]

ATTEMPTS = 3
TIMEOUT_SECONDS = 10
RETRY_DELAY_SECONDS = 2
INTERVAL_SECONDS = 60
# A tick has 60 seconds, and a run has up to a few hundred events: the first ticks send the
# week before in parts, the oldest run first.
RUNS_PER_TICK = 10
FIRST_WINDOW = timedelta(days=7)

# What a check's sample holds: a warning is not a failure (dbt's `warn` tests keep a run green).
CHECK_PASSED, CHECK_WARNED, CHECK_FAILED = 0, 1, 2


@dataclass(frozen=True)
class Sample:
    name: str
    labels: Mapping[str, str]
    value: float
    at: float  # seconds since 1970, UTC


def exposition(samples: Iterator[Sample]) -> str:
    """The samples in Prometheus' text format, one a line, with the time in milliseconds."""

    def quoted(value: str) -> str:
        return value.replace("\\", r"\\").replace('"', r"\"").replace("\n", r"\n")

    lines = []
    for sample in samples:
        # An empty label is the same as no label, so what is unknown is left out.
        labels = ",".join(f'{k}="{quoted(v)}"' for k, v in sorted(sample.labels.items()) if v)
        lines.append(f"{sample.name}{{{labels}}} {sample.value:.15g} {round(sample.at * 1000)}\n")
    return "".join(lines)


def _step_stage(job: JobDefinition | None, step: str) -> str:
    """The stage a step declares: its op's own tag, or the one its assets share."""
    if job is None or not job.graph.has_node_named(step):
        return ""
    own = job.graph.node_named(step).definition.tags.get(STAGE_TAG)
    if own:
        return own
    assets = job.asset_layer.get_assets_def_for_node(NodeHandle(step, parent=None))
    stages = {spec.tags.get(STAGE_TAG, "") for spec in assets.specs} if assets else set()
    return stages.pop() if len(stages) == 1 else ""


def _asset_stage(graph: AssetGraph, key: AssetKey) -> str:
    return graph.get(key).tags.get(STAGE_TAG, "") if graph.has(key) else ""


def run_samples(
    instance: DagsterInstance, repository: RepositoryDefinition, record: RunRecord, environment: str
) -> Iterator[Sample]:
    """Everything one finished run measured. What was not measured has no sample."""
    run, end = record.dagster_run, record.end_time
    if end is None:
        raise RuntimeError(f"run {run.run_id} finished with no end time")
    labels = {
        "env": environment,
        "job": run.job_name,
        "project": run.tags.get(PROJECT_TAG, ""),
    }

    def outcome(
        name: str, succeeded: bool, start: float | None, stop: float | None, **more: str
    ) -> Iterator[Sample]:
        yield Sample(f"{name}_success", {**labels, **more}, float(succeeded), end)
        if start is not None and stop is not None:
            yield Sample(f"{name}_duration_seconds", {**labels, **more}, stop - start, end)

    yield from outcome(
        "lagom_run", run.status is DagsterRunStatus.SUCCESS, record.start_time, record.end_time
    )

    job = repository.get_job(run.job_name) if repository.has_job(run.job_name) else None
    for step in instance.get_run_step_stats(run.run_id):
        # A step that never started has no result; one that started and has no end was cut
        # short with its run (a killed Pod, a cancelled run), which is not a success.
        if step.start_time is None or step.status is StepEventStatus.SKIPPED:
            continue
        yield from outcome(
            "lagom_step",
            step.status is StepEventStatus.SUCCESS,
            step.start_time,
            step.end_time,
            step=step.step_key,
            stage=_step_stage(job, step.step_key),
        )
    yield from _asset_samples(instance, repository.asset_graph, run.run_id, labels, end)


def _asset_samples(
    instance: DagsterInstance, graph: AssetGraph, run_id: str, labels: Mapping[str, str], end: float
) -> Iterator[Sample]:
    types = {
        DagsterEventType.ASSET_MATERIALIZATION,
        DagsterEventType.ASSET_CHECK_EVALUATION,
    }
    for entry in instance.all_logs(run_id, of_type=types):
        if materialization := entry.asset_materialization:
            key = materialization.asset_key
            of_asset = {**labels, "asset": key.path[-1], "stage": _asset_stage(graph, key)}
            yield Sample(
                "lagom_asset_materialized_timestamp_seconds", of_asset, entry.timestamp, end
            )
            for metadata, name in (
                ("rows", "lagom_asset_rows"),
                ("watermark", "lagom_asset_watermark_timestamp_seconds"),
            ):
                if (found := materialization.metadata.get(metadata)) is not None:
                    yield Sample(name, of_asset, float(str(found.value)), end)
        elif check := entry.asset_check_evaluation:
            if check.passed:
                result = CHECK_PASSED
            elif check.severity is AssetCheckSeverity.WARN:
                result = CHECK_WARNED
            else:
                result = CHECK_FAILED
            of_check = {**labels, "asset": check.asset_key.path[-1], "check": check.check_name}
            yield Sample("lagom_check_result", of_check, result, end)


def push(url: str, body: str) -> None:
    """POST the samples; raise once `ATTEMPTS` failed. A redirect is not followed."""
    reason = ""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            response = requests.post(
                url.rstrip("/") + IMPORT_PATH,
                data=body.encode(),
                timeout=TIMEOUT_SECONDS,
                allow_redirects=False,
            )
        except requests.RequestException as error:
            reason = type(error).__name__
        else:
            if 200 <= response.status_code < 300:
                return
            reason = f"HTTP {response.status_code}"
        if attempt < ATTEMPTS:
            time.sleep(RETRY_DELAY_SECONDS)
    raise RuntimeError(f"VictoriaMetrics took no samples after {ATTEMPTS} attempts: {reason}")


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(
            f"environment variable {name} is not set: infra/dagster-prod/values.yaml sets it on "
            "the code server"
        )
    return value


def build_stage_metrics_sensor() -> SensorDefinition:
    @sensor(
        name="stage_metrics",
        minimum_interval_seconds=INTERVAL_SECONDS,
        default_status=DefaultSensorStatus.RUNNING,
    )
    def stage_metrics(context: SensorEvaluationContext) -> SkipReason:
        url, environment = _require(URL_VAR), _require(ENVIRONMENT_VAR)
        repository = context.repository_def
        if repository is None:
            raise RuntimeError("the sensor was evaluated without its repository")
        since = (
            datetime.fromisoformat(context.cursor)
            if context.cursor
            else datetime.now(UTC) - FIRST_WINDOW
        )
        records = context.instance.get_run_records(
            RunsFilter(statuses=FINISHED, updated_after=since),
            limit=RUNS_PER_TICK,
            order_by="update_timestamp",
            ascending=True,
        )
        if not records:
            return SkipReason("no run finished since the last push")
        body = exposition(
            sample
            for record in records
            for sample in run_samples(context.instance, repository, record, environment)
        )
        push(url, body)
        context.update_cursor(records[-1].update_timestamp.isoformat())
        return SkipReason(f"sent {body.count(chr(10))} samples of {len(records)} run(s)")

    return stage_metrics
