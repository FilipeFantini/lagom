"""Build the portal and publish it under `portal/` (ADR-0063, decisions 1 and 5).

The last step of the `dashboards` job, after the reports and dbt's
documentation, with their bucket and credentials. It reads the dbt manifest
the image carries, the jobs' project tags and each job's runs in the Dagster
instance; it writes static pages and the two font files.
"""

import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path

from dagster import DagsterInstance, DagsterRunStatus, RunsFilter

from lagom_orchestration.dbt_docs import external_loads
from lagom_orchestration.portal.collect import collect
from lagom_orchestration.portal.registry import load_registry
from lagom_orchestration.portal.render import JobHealth, render

PREFIX = "portal/"
FONTS = ("archivo.woff2", "plex-mono.woff2")


def job_health(instance: DagsterInstance, jobs: Iterable[str]) -> dict[str, JobHealth]:
    """Each job's last success and the status of its last finished run."""
    finished = [DagsterRunStatus.SUCCESS, DagsterRunStatus.FAILURE, DagsterRunStatus.CANCELED]
    health = {}
    for job in jobs:
        last = instance.get_run_records(RunsFilter(job_name=job, statuses=finished), limit=1)
        success = instance.get_run_records(
            RunsFilter(job_name=job, statuses=[DagsterRunStatus.SUCCESS]), limit=1
        )
        health[job] = JobHealth(
            last_success=(
                datetime.fromtimestamp(success[0].end_time, UTC)
                if success and success[0].end_time is not None
                else None
            ),
            last_status=last[0].dagster_run.status.value if last else None,
        )
    return health


def build_portal(
    repo: Path,
    manifest: Mapping[str, object],
    job_tags: Mapping[str, str],
    health: Mapping[str, JobHealth],
    built_at: datetime,
) -> dict[str, bytes]:
    """Every object of the portal, checked: no page loads from another host."""
    registry = load_registry(repo / "data/portal/projects.yaml", repo / "data/portal/tools.yaml")
    objects = render(collect(registry, manifest, job_tags), registry, health, built_at)
    for key, body in objects.items():
        if key.endswith(".html") and (loads := external_loads(body.decode("utf-8"))):
            raise RuntimeError(f"{key} loads from another host: {', '.join(loads)}")
    for font in FONTS:
        objects[f"{PREFIX}{font}"] = (repo / "data/portal/fonts" / font).read_bytes()
    return objects


def read_manifest(path: Path) -> dict[str, object]:
    manifest: dict[str, object] = json.loads(path.read_text())
    return manifest
