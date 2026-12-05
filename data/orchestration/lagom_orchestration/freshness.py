"""Run dbt's independent source freshness checks and surface their results in Dagster."""

from pathlib import Path
from tempfile import TemporaryDirectory

from dagster import Failure, OpExecutionContext, op
from dagster_dbt import DbtCliResource

from lagom_orchestration.memory import log_memory_peak
from lagom_orchestration.observability import STAGE_TAG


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
        except FileNotFoundError:
            # dbt's raw errors can contain connection details. Report a safe
            # message here, including when a failed invocation produced no artifact.
            raise Failure("dbt source freshness did not produce sources.json") from None

    if not results:
        raise Failure("dbt source freshness checked no sources")

    errors = []
    for result in results:
        source = result["unique_id"].split(".", 2)[-1]
        status = result["status"]
        if status == "runtime error":
            errors.append(f"{source}: dbt could not measure freshness")
            continue
        newest = result["max_loaded_at"]
        # dbt substitutes year 1 when MAX returns NULL.
        if newest.startswith("0001-01-01T"):
            errors.append(f"{source}: no source timestamp")
            continue
        message = (
            f"{source}: {status}, newest at {newest} "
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
