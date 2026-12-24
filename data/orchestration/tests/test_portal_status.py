"""What the portal says about the platform comes from Dagster's own records (ADR-0066)."""

from datetime import UTC, datetime

import pytest
from dagster import (
    AssetCheckKey,
    AssetCheckResult,
    AssetCheckSeverity,
    AssetKey,
    DagsterInstance,
    MaterializeResult,
    MetadataValue,
    OpExecutionContext,
    asset,
    asset_check,
    job,
    materialize,
    op,
)

from lagom_orchestration.portal.status import (
    Checks,
    JobHealth,
    TableState,
    check_counts,
    cron_words,
    job_health,
    table_states,
)


@op(config_schema={"fail": bool})
def step(context: OpExecutionContext) -> None:
    if context.op_config["fail"]:
        raise RuntimeError("a secret in an error")


@job(name="usgs")
def usgs() -> None:
    step()


def _run(instance: DagsterInstance, fail: bool) -> None:
    usgs.execute_in_process(
        instance=instance,
        run_config={"ops": {"step": {"config": {"fail": fail}}}},
        raise_on_error=False,
    )


def test_a_jobs_runs_are_oldest_first_and_a_failure_keeps_the_last_success() -> None:
    instance = DagsterInstance.ephemeral()
    _run(instance, fail=False)
    _run(instance, fail=True)
    health = job_health(instance, ["usgs", "never_ran"])
    assert health["usgs"].recent == ("SUCCESS", "FAILURE")
    assert health["usgs"].last_success is not None
    assert health["usgs"].seconds is not None and health["usgs"].seconds >= 0
    assert health["never_ran"] == JobHealth()


@asset(key_prefix="gold")
def fct_a() -> MaterializeResult[None]:
    watermark = MetadataValue.timestamp(datetime(2026, 12, 1, tzinfo=UTC))
    return MaterializeResult(metadata={"rows": 1234, "watermark": watermark})


@asset_check(asset=AssetKey(["gold", "fct_a"]))
def good() -> AssetCheckResult:
    return AssetCheckResult(passed=True)


@asset_check(asset=AssetKey(["gold", "fct_a"]))
def bad() -> AssetCheckResult:
    return AssetCheckResult(passed=False)


@asset_check(asset=AssetKey(["gold", "fct_a"]))
def rare() -> AssetCheckResult:
    return AssetCheckResult(passed=False, severity=AssetCheckSeverity.WARN)


def test_a_tables_rows_and_watermark_and_the_checks_are_the_last_builds() -> None:
    instance = DagsterInstance.ephemeral()
    materialize([fct_a, good, bad, rare], instance=instance)
    states = table_states(instance, ["fct_a", "fct_never_built"])
    assert states["fct_a"] == TableState(1234, datetime(2026, 12, 1, tzinfo=UTC))
    assert states["fct_never_built"] == TableState()
    names = ("good", "bad", "rare", "never")
    keys = [AssetCheckKey(AssetKey(["gold", "fct_a"]), name) for name in names]
    assert check_counts(instance, keys) == Checks(total=3, passed=1, warned=1)


@pytest.mark.parametrize(
    ("cron", "words"),
    [
        ("0 6,18 * * *", "every day at 06:00 and 18:00 UTC"),
        ("15 4 * * *", "every day at 04:15 UTC"),
        ("20 */2 * * *", "every 2 hours"),
        ("50 * * * *", "every hour"),
    ],
)
def test_a_schedule_in_words(cron: str, words: str) -> None:
    assert cron_words(cron) == words


def test_a_schedule_of_another_shape_is_an_error_and_not_a_wrong_sentence() -> None:
    with pytest.raises(ValueError, match="no words for the schedule"):
        cron_words("0 6 * * 1")
