"""Run dbt's independent source freshness checks and surface their results in Dagster."""

from pathlib import Path
from tempfile import TemporaryDirectory

from dagster import Failure, OpExecutionContext, op
from dagster_dbt import DbtCliResource

from lagom_orchestration.memory import log_memory_peak
from lagom_orchestration.observability import STAGE_TAG

# dlt's load id, the load's start in Unix seconds as text, which every row dlt writes carries.
LOAD_TIME_COLUMN = "_dlt_load_id"


@op(tags={STAGE_TAG: "test"})
def check_source_freshness(context: OpExecutionContext, freshness_dbt: DbtCliResource) -> None:
    # A new directory per run prevents an interrupted dbt command from leaving
    # a previous run's sources.json available to the next run.
    with TemporaryDirectory(prefix="lagom-freshness-") as directory:
        invocation = freshness_dbt.cli(
            ["source", "freshness"],
            target_path=Path(directory),
            raise_on_error=False,
        )
        successful = invocation.is_successful()
        log_memory_peak(context)
        try:
            results = invocation.get_artifact("sources.json")["results"]
            sources = invocation.get_artifact("manifest.json")["sources"]
        except FileNotFoundError:
            # dbt's raw errors can contain connection details. Report a safe
            # message here, including when a failed invocation produced no artifact.
            raise Failure("dbt source freshness did not produce its result and manifest") from None

    expected = {
        source_id
        for source_id, source in sources.items()
        if any(
            limit.get("count") is not None
            for name, limit in (source.get("freshness") or {}).items()
            if name in {"warn_after", "error_after"} and limit
        )
    }
    if not results and not expected:
        raise Failure("dbt source freshness checked no sources")
    # Sources measured by when dlt loaded them, not by a time the data carries: their message
    # says so, so that nobody reads the newest load as the newest hour of data.
    load_timed = {
        source_id
        for source_id, source in sources.items()
        if LOAD_TIME_COLUMN in (source.get("loaded_at_field") or "")
    }

    # dbt can omit a source whose query raised from sources.json.
    reported = {result["unique_id"] for result in results}
    errors = [
        f"{source_id.split('.', 2)[-1]}: dbt returned no freshness result"
        for source_id in sorted(expected - reported)
    ]
    for result in results:
        source = result["unique_id"].split(".", 2)[-1]
        status = result["status"]
        if status == "runtime error":
            errors.append(f"{source}: dbt could not measure freshness")
            continue
        newest = result["max_loaded_at"]
        by_load = result["unique_id"] in load_timed
        # dbt substitutes year 1 when MAX returns NULL.
        if newest.startswith("0001-01-01T"):
            errors.append(f"{source}: no {'load time' if by_load else 'source timestamp'}")
            continue
        what = "newest load (a load time, not an hour of data)" if by_load else "newest"
        message = (
            f"{source}: {status}, {what} at {newest} "
            f"({result['max_loaded_at_time_ago_in_s'] / 3600:.2f} h old)"
        )
        if status == "pass":
            context.log.info(message)
        elif status == "warn":
            context.log.warning(message)
        else:
            errors.append(message)

    if errors:
        raise Failure("Source freshness failed:\n" + "\n".join(errors))
    if not successful:
        raise Failure("dbt source freshness exited unsuccessfully")
