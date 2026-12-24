"""Collect what each portal project page lists (ADR-0063).

The dbt manifest names every gold model and every exposure; the job tags name
every scheduled job. ``collect`` matches them against the registries so each
``ProjectView`` holds the project's tables (gold models under its marts
folder), its reports (exposures that depend on one of those tables) and its
jobs (the ones tagged with the project's job tag). Missing or blank
descriptions become an empty string: the metadata contract requires a
description for gold, but the portal must not crash on a bad entry.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from lagom_orchestration.portal.registry import Project, Registry


@dataclass(frozen=True)
class Table:
    """One gold model listed on a project page."""

    name: str
    description: str
    href: str
    # Measured by its last build, filled in when the page is rendered.
    rows: int | None = None
    newest: datetime | None = None


@dataclass(frozen=True)
class Report:
    """One exposure listed on a project page."""

    title: str
    description: str
    href: str


@dataclass(frozen=True)
class ProjectView:
    """Everything one project page lists: tables, reports and jobs."""

    project: Project
    tables: tuple[Table, ...]
    reports: tuple[Report, ...]
    jobs: tuple[str, ...]


def _description(node: Mapping[str, Any]) -> str:
    value = node.get("description")
    return value if isinstance(value, str) and value.strip() else ""


def _table(node: Mapping[str, Any]) -> Table:
    return Table(
        name=node["name"],
        description=_description(node),
        href=f"/docs/index.html#!/model/{node['unique_id']}",
    )


def _report(exposure: Mapping[str, Any]) -> Report:
    label = exposure.get("label")
    title = label if isinstance(label, str) and label.strip() else exposure["name"]
    url = exposure.get("url")
    if not isinstance(url, str) or not url.strip():
        # The metadata contract requires a url; a link to nowhere must not ship.
        raise ValueError(f"exposure {exposure['name']!r} has no url")
    return Report(title=title, description=_description(exposure), href=url)


def _is_gold_model(node: Mapping[str, Any]) -> bool:
    fqn = node.get("fqn")
    return (
        node.get("resource_type") == "model"
        and isinstance(fqn, list)
        and len(fqn) >= 3
        and fqn[1] == "marts"
    )


def collect(
    registry: Registry, manifest: Mapping[str, Any], job_tags: Mapping[str, str]
) -> tuple[ProjectView, ...]:
    """Build one ``ProjectView`` per registry project, in registry order."""
    models = [node for node in manifest["nodes"].values() if _is_gold_model(node)]
    exposures = list(manifest["exposures"].values())
    return tuple(
        _project_view(project, models, exposures, job_tags) for project in registry.projects
    )


def _project_view(
    project: Project,
    models: list[Mapping[str, Any]],
    exposures: list[Mapping[str, Any]],
    job_tags: Mapping[str, str],
) -> ProjectView:
    tables: tuple[Table, ...] = ()
    reports: tuple[Report, ...] = ()
    if project.marts is not None:
        gold = [node for node in models if node["fqn"][2] == project.marts]
        gold.sort(key=lambda node: node["name"])
        tables = tuple(_table(node) for node in gold)
        table_ids = frozenset(node["unique_id"] for node in gold)
        related = [
            _report(exposure)
            for exposure in exposures
            # The portal's own pages are exposures too, and are not reports to list on a page.
            if not str(exposure.get("url")).startswith("/portal/")
            and table_ids & set(exposure.get("depends_on", {}).get("nodes", []))
        ]
        related.sort(key=lambda report: report.title)
        reports = tuple(related)
    jobs = tuple(sorted(job for job, tag in job_tags.items() if tag == project.job_tag))
    return ProjectView(project=project, tables=tables, reports=reports, jobs=jobs)
