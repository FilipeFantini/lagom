"""``collect`` builds each project page's tables, reports and jobs (ADR-0063).

The tests build a small manifest dict in memory: no fixture file, no dbt run.
They pin the marts-folder match, the docs hrefs, the exposure label fallback,
the job-tag grouping and the registry order.
"""

from typing import Any

import pytest

from lagom_orchestration.portal.collect import collect
from lagom_orchestration.portal.registry import Project, Registry


def _project(project_id: str, marts: str | None, job_tag: str) -> Project:
    return Project(
        id=project_id,
        title=project_id.upper(),
        question=f"Is {project_id}?",
        marts=marts,
        job_tag=job_tag,
    )


def _model(unique_id: str, fqn: list[str], description: Any = "A model.") -> dict[str, Any]:
    return {
        "resource_type": "model",
        "unique_id": unique_id,
        "name": fqn[-1],
        "description": description,
        "fqn": fqn,
    }


def _manifest() -> dict[str, Any]:
    return {
        "nodes": {
            "model.lagom.fct_earthquakes": _model(
                "model.lagom.fct_earthquakes", ["lagom", "marts", "alpha", "fct_earthquakes"]
            ),
            "model.lagom.dim_regions": _model(
                "model.lagom.dim_regions", ["lagom", "marts", "alpha", "dim_regions"]
            ),
            "model.lagom.fct_rains": _model(
                "model.lagom.fct_rains", ["lagom", "marts", "beta", "fct_rains"]
            ),
            "model.lagom.stg_x": _model(
                "model.lagom.stg_x", ["lagom", "staging", "alpha", "stg_x"]
            ),
        },
        "exposures": {
            "exposure.lagom.quakes_report": {
                "name": "quakes_report",
                "label": "Earthquakes report",
                "description": "Quakes by region.",
                "url": "/earthquakes.html",
                "depends_on": {"nodes": ["model.lagom.fct_earthquakes"]},
            },
            "exposure.lagom.rains_report": {
                "name": "rains_report",
                "label": None,
                "description": None,
                "url": "/rains.html",
                "depends_on": {"nodes": ["model.lagom.fct_rains"]},
            },
        },
    }


def _registry() -> Registry:
    return Registry(
        projects=(_project("a", "alpha", "ta"), _project("b", None, "tb")),
        jobs=(),
        tools=(),
        documentation=(),
    )


def test_tables_are_the_projects_gold_models_sorted_with_docs_hrefs() -> None:
    views = collect(_registry(), _manifest(), {"j1": "ta", "j0": "ta", "j2": "tb", "j3": "other"})
    a = views[0]
    assert [table.name for table in a.tables] == ["dim_regions", "fct_earthquakes"]
    assert a.tables[1].href == "/docs/index.html#!/model/model.lagom.fct_earthquakes"


def test_reports_only_the_exposures_on_the_projects_own_tables() -> None:
    views = collect(_registry(), _manifest(), {"j1": "ta", "j0": "ta", "j2": "tb", "j3": "other"})
    a = views[0]
    assert [(report.title, report.href) for report in a.reports] == [
        ("Earthquakes report", "/earthquakes.html")
    ]
    # Project b has no marts folder, so its exposure list stays empty even
    # though the manifest holds two exposures.
    assert views[1].reports == ()


def test_the_portals_own_pages_are_not_listed_as_reports() -> None:
    manifest = _manifest()
    manifest["exposures"]["exposure.lagom.quakes_report"]["url"] = "/portal/a.html"
    assert collect(_registry(), manifest, {})[0].reports == ()


def test_report_title_falls_back_to_the_name_when_the_label_is_missing() -> None:
    manifest = _manifest()
    manifest["exposures"]["exposure.lagom.rains_report"]["depends_on"]["nodes"] = [
        "model.lagom.dim_regions"
    ]
    views = collect(_registry(), manifest, {"j1": "ta", "j0": "ta", "j2": "tb", "j3": "other"})
    titles = [report.title for report in views[0].reports]
    assert titles == ["Earthquakes report", "rains_report"]
    assert views[0].reports[1].description == ""


def test_jobs_are_the_tagged_job_names_sorted() -> None:
    views = collect(_registry(), _manifest(), {"j1": "ta", "j0": "ta", "j2": "tb", "j3": "other"})
    assert views[0].jobs == ("j0", "j1")
    assert views[1].jobs == ("j2",)
    assert views[1].tables == ()


def test_staging_model_is_never_a_table() -> None:
    views = collect(_registry(), _manifest(), {"j1": "ta", "j0": "ta", "j2": "tb", "j3": "other"})
    names = {table.name for view in views for table in view.tables}
    assert "stg_x" not in names


def test_view_order_follows_the_registry() -> None:
    views = collect(_registry(), _manifest(), {"j1": "ta", "j0": "ta", "j2": "tb", "j3": "other"})
    assert [view.project.id for view in views] == ["a", "b"]


def test_a_report_without_a_url_fails() -> None:
    project = Project(id="a", title="A", question="Q?", marts="alpha", job_tag="ta")
    registry = Registry(projects=(project,), jobs=(), tools=(), documentation=())
    manifest = {
        "nodes": {
            "model.lagom.m": {
                "resource_type": "model",
                "unique_id": "model.lagom.m",
                "name": "m",
                "description": "d",
                "fqn": ["lagom", "marts", "alpha", "m"],
            }
        },
        "exposures": {
            "exposure.lagom.e": {
                "name": "e",
                "label": "E",
                "description": "d",
                "url": None,
                "depends_on": {"nodes": ["model.lagom.m"]},
            }
        },
    }
    with pytest.raises(ValueError, match="'e' has no url"):
        collect(registry, manifest, {})
