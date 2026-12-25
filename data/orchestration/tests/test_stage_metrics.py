"""What a finished run sends to VictoriaMetrics (ADR-0059, decision 7), and when again."""

import re
from datetime import UTC, datetime

import pytest
import requests_mock
from dagster import (
    AssetCheckResult,
    AssetCheckSeverity,
    AssetCheckSpec,
    AssetKey,
    AssetSelection,
    DagsterInstance,
    Definitions,
    MaterializeResult,
    MetadataValue,
    asset,
    build_sensor_context,
    define_asset_job,
    in_process_executor,
    job,
    op,
)

from lagom_orchestration import stage_metrics
from lagom_orchestration.stage_metrics import Sample, exposition

URL = "http://metrics.test:8428"
WATERMARK = 1766600000.0


@asset(
    key_prefix="gold",
    group_name="tides",
    tags={"lagom/stage": "transform"},
    check_specs=[
        AssetCheckSpec(name, asset=AssetKey(["gold", "fct_tides"]))
        for name in ("fine", "only_a_warning", "broken")
    ],
)
def fct_tides():  # type: ignore[no-untyped-def]
    warn, error = AssetCheckSeverity.WARN, AssetCheckSeverity.ERROR
    yield MaterializeResult(
        metadata={"rows": 1200, "watermark": MetadataValue.timestamp(WATERMARK)},
        check_results=[
            AssetCheckResult(check_name="fine", passed=True),
            AssetCheckResult(check_name="only_a_warning", passed=False, severity=warn),
            AssetCheckResult(check_name="broken", passed=False, severity=error),
        ],
    )


@asset(group_name="tides", tags={"lagom/stage": "publish"}, deps=[fct_tides])
def tide_page() -> None:
    raise ValueError("no page")


@op(tags={"lagom/stage": "maintenance"})
def sweep() -> None:
    pass


@job(tags={"lagom/project": "platform"})
def housekeeping() -> None:
    sweep()


# A project this repository does not have: nothing in the code names it.
DEFS = Definitions(
    assets=[fct_tides, tide_page],
    jobs=[
        define_asset_job(
            "tides", AssetSelection.groups("tides"), tags={"lagom/project": "sea_level"}
        ),
        housekeeping,
    ],
    executor=in_process_executor,
)
REPOSITORY = DEFS.get_repository_def()


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VICTORIAMETRICS_URL", URL)
    monkeypatch.setenv("LAGOM_ENVIRONMENT", "prod")
    monkeypatch.setattr(stage_metrics.time, "sleep", lambda _: None)


@pytest.fixture
def instance():  # type: ignore[no-untyped-def]
    with DagsterInstance.ephemeral() as made:
        yield made


def run(instance: DagsterInstance, name: str) -> None:
    REPOSITORY.get_job(name).execute_in_process(instance=instance, raise_on_error=False)


def tick(instance: DagsterInstance, cursor: str | None = None, status: int = 204):  # type: ignore[no-untyped-def]
    """One evaluation: the context, and the body of each request made."""
    context = build_sensor_context(instance=instance, cursor=cursor, repository_def=REPOSITORY)
    with requests_mock.Mocker() as http:
        http.post(f"{URL}/api/v1/import/prometheus", status_code=status)
        try:
            stage_metrics.build_stage_metrics_sensor()(context)
        except RuntimeError as error:
            return context, [r.text for r in http.request_history], str(error)
    return context, [r.text for r in http.request_history], None


def without_times(body: str) -> dict[str, str]:
    """Series and value; durations and the time of materialization are not fixed in a test."""
    found = {}
    for line in body.splitlines():
        match = re.fullmatch(r"(\S+\{.*\}) (\S+) (\d{13})", line)
        assert match, line
        varies = "_duration_" in line or "_materialized_" in line
        found[match[1]] = "~" if varies else match[2]
    return found


def test_a_failed_run_of_an_unknown_project_sends_its_run_steps_tables_and_checks(instance) -> None:  # type: ignore[no-untyped-def]
    run(instance, "tides")
    _, (body,), error = tick(instance)
    assert error is None
    base = 'env="prod",job="tides",project="sea_level"'
    table = f'asset="fct_tides",{base},stage="transform"'

    def check(name: str) -> str:
        return f'lagom_check_result{{asset="fct_tides",check="{name}",{base}}}'

    built = f'{{{base},stage="transform",step="gold__fct_tides"}}'
    page = f'{{{base},stage="publish",step="tide_page"}}'
    assert without_times(body) == {
        f"lagom_run_success{{{base}}}": "0",
        f"lagom_run_duration_seconds{{{base}}}": "~",
        f"lagom_step_success{built}": "1",
        f"lagom_step_duration_seconds{built}": "~",
        f"lagom_step_success{page}": "0",
        f"lagom_step_duration_seconds{page}": "~",
        f"lagom_asset_materialized_timestamp_seconds{{{table}}}": "~",
        f"lagom_asset_rows{{{table}}}": "1200",
        f"lagom_asset_watermark_timestamp_seconds{{{table}}}": "1766600000",
        check("fine"): "0",
        check("only_a_warning"): "1",
        check("broken"): "2",
    }
    # Every sample carries the run's end, so a late push does not move it.
    end = instance.get_run_records()[0].end_time
    assert {line.rsplit(" ", 1)[1] for line in body.splitlines()} == {str(round(end * 1000))}


def test_a_successful_run_of_ops_sends_its_stage_from_the_op(instance) -> None:  # type: ignore[no-untyped-def]
    run(instance, "housekeeping")
    _, (body,), _ = tick(instance)
    base = 'env="prod",job="housekeeping",project="platform"'
    found = without_times(body)
    assert found[f"lagom_run_success{{{base}}}"] == "1"
    assert found[f'lagom_step_success{{{base},stage="maintenance",step="sweep"}}'] == "1"


def test_a_run_is_sent_once_and_the_next_tick_sends_only_what_is_new(instance) -> None:  # type: ignore[no-untyped-def]
    run(instance, "tides")
    first, bodies, _ = tick(instance)
    assert len(bodies) == 1
    again, bodies, _ = tick(instance, first.cursor)
    assert bodies == [] and again.cursor == first.cursor
    run(instance, "housekeeping")
    _, (body,), _ = tick(instance, first.cursor)
    assert "housekeeping" in body and "tides" not in body


def test_a_backlog_is_sent_oldest_first_in_parts(instance, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(stage_metrics, "RUNS_PER_TICK", 2)
    for name in ("tides", "housekeeping", "housekeeping"):
        run(instance, name)
    first, (body,), _ = tick(instance)
    assert body.count("lagom_run_success") == 2 and "tides" in body
    _, (body,), _ = tick(instance, first.cursor)
    assert body.count("lagom_run_success") == 1


def test_a_refused_push_fails_the_tick_and_the_run_is_sent_again(instance) -> None:  # type: ignore[no-untyped-def]
    run(instance, "housekeeping")
    failed, bodies, error = tick(instance, status=503)
    assert error == "VictoriaMetrics took no samples after 3 attempts: HTTP 503"
    assert len(bodies) == 3
    assert failed.cursor is None
    _, (body,), error = tick(instance, failed.cursor)
    assert error is None and body == bodies[0]


@pytest.mark.parametrize("name", ["VICTORIAMETRICS_URL", "LAGOM_ENVIRONMENT"])
def test_a_missing_variable_fails_the_tick_by_name(instance, monkeypatch, name: str) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.delenv(name)
    _, bodies, error = tick(instance)
    assert error is not None and name in error
    assert bodies == []


def test_a_step_cut_short_with_its_run_is_not_a_success(instance, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """A Pod killed for memory writes no end for its step."""
    from dagster._core.execution.stats import RunStepKeyStatsSnapshot, StepEventStatus

    run(instance, "housekeeping")
    record = instance.get_run_records()[0]
    cut = RunStepKeyStatsSnapshot("r", "sweep", StepEventStatus.IN_PROGRESS, start_time=1.0)
    waiting = RunStepKeyStatsSnapshot("r", "later")
    monkeypatch.setattr(instance, "get_run_step_stats", lambda _: [cut, waiting])
    steps = [
        s
        for s in stage_metrics.run_samples(instance, REPOSITORY, record, "prod")
        if s.name.startswith("lagom_step")
    ]
    assert [(s.name, s.labels["step"], s.value) for s in steps] == [
        ("lagom_step_success", "sweep", 0.0)
    ]


def test_a_label_is_escaped_and_an_unknown_one_left_out() -> None:
    at = datetime(2026, 12, 25, 6, 0, tzinfo=UTC).timestamp()
    sample = Sample("lagom_x", {"b": 'say "hi"\\\n', "a": "", "c": "é"}, 1778280, at)
    assert exposition(iter([sample])) == (
        'lagom_x{b="say \\"hi\\"\\\\\\n",c="é"} 1778280 1798178400000\n'
    )
