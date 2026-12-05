"""Dagster's stage tags and measurements for warehouse materializations."""

from collections.abc import Iterator, Mapping
from contextlib import closing
from typing import Any

from dagster import AssetExecutionContext, MetadataValue, Output
from dagster_dbt import DagsterDbtTranslator, DbtCliInvocation
from dagster_dbt.errors import DagsterDbtCliRuntimeError

from lagom_orchestration.lake import _execute, _identifier, attach_lake

PROJECT_TAG = "lagom/project"
STAGE_TAG = "lagom/stage"
ASSET_STAGES = {"ingest", "transform", "verdict", "publish", "maintenance"}


class WarehouseTranslator(DagsterDbtTranslator):
    def get_tags(self, dbt_resource_props: Mapping[str, Any]) -> Mapping[str, str]:
        return {**super().get_tags(dbt_resource_props), STAGE_TAG: "transform"}

    def get_metadata(self, dbt_resource_props: Mapping[str, Any]) -> Mapping[str, Any]:
        metadata = dict(super().get_metadata(dbt_resource_props))
        if (
            dbt_resource_props["resource_type"] == "model"
            and dbt_resource_props["schema"] == "gold"
        ):
            metadata["lagom/relation"] = dbt_resource_props["relation_name"]
            column = dbt_resource_props["config"]["meta"].get("watermark_column")
            if column is not None:
                metadata["lagom/watermark_column"] = column
        return metadata


def off_step_checks(context: AssetExecutionContext) -> list[str]:
    """Keep dbt's eager selection from running a check before its target asset."""
    selected_checks = context.selected_asset_check_keys
    selected_assets = context.selected_asset_keys
    return sorted(
        f"fqn:{spec.name}"
        for spec in context.assets_def.node_check_specs_by_output_name.values()
        if spec.key not in selected_checks
        and any(dep.asset_key in selected_assets for dep in spec.additional_deps)
    )


def warehouse_events(context: AssetExecutionContext, invocation: DbtCliInvocation) -> Iterator[Any]:
    # Finish dbt before reading the lake in this process. A local DuckLake catalog
    # cannot be opened here while dbt still holds its write lock.
    events: list[Any] = []
    try:
        events.extend(invocation.stream())
    except DagsterDbtCliRuntimeError:
        # Preserve the models and checks that ran before the failure.
        yield from events
        raise

    queries = {}
    for event in events:
        if isinstance(event, Output):
            key = context.assets_def.keys_by_output_name[event.output_name]
            spec = context.assets_def.get_asset_spec(key)
            relation = spec.metadata.get("lagom/relation")
            if relation is not None:
                column = spec.metadata.get("lagom/watermark_column")
                timestamp = f", epoch(max({_identifier(column)}))" if column is not None else ""
                queries[event.output_name] = f"SELECT count(*){timestamp} FROM {relation}"

    measurements = {}
    if queries:
        with closing(attach_lake(read_only=True)) as connection:
            for output, query in queries.items():
                result = _execute(connection, query).fetchone()
                if result is None:
                    raise RuntimeError(f"No measurement returned for dbt output {output}")
                rows, *watermark = result
                metadata: dict[str, MetadataValue] = {"rows": MetadataValue.int(rows)}
                if watermark and watermark[0] is not None:
                    metadata["watermark"] = MetadataValue.timestamp(watermark[0])
                measurements[output] = metadata

    for event in events:
        if isinstance(event, Output) and event.output_name in measurements:
            context.add_output_metadata(
                measurements[event.output_name], output_name=event.output_name
            )
        yield event
