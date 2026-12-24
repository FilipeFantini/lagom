"""The portal registries load from the real YAML files and reject bad entries.

ADR-0063 makes CI fail when a marts folder, a job tag or an ops path has no
portal entry; these tests pin the loader and the two check functions behind it.
"""

from pathlib import Path

import pytest

from lagom_orchestration.portal.registry import (
    load_registry,
    missing_jobs,
    missing_projects,
    missing_tools,
)

REPO = Path(__file__).resolve().parents[3]

MINIMAL_PROJECTS = """
projects:
  - id: a
    title: A
    question: Is A well?
    marts: null
    job_tag: a
"""

MINIMAL_TOOLS = """
tools:
  - title: T
    icon: "▶"
    description: The T tool.
    href: https://ops.ofantini.com/t/
documentation: []
"""


MINIMAL_JOBS = """
jobs:
  - name: j
    title: J
    description: Does J.
"""


def _folder(tmp_path: Path, **files: str) -> Path:
    """A registry folder: the smallest valid files, with the ones given in their place."""
    contents = {"projects": MINIMAL_PROJECTS, "jobs": MINIMAL_JOBS, "tools": MINIMAL_TOOLS, **files}
    for name, content in contents.items():
        (tmp_path / f"{name}.yaml").write_text(content, encoding="utf-8")
    return tmp_path


def test_real_registries_load() -> None:
    registry = load_registry(REPO / "data/portal")
    assert {project.id for project in registry.projects} == {"seismic", "endurance", "platform"}
    tools = {link.title: link for link in registry.tools}
    assert tools["Dagster"].login is True
    assert tools["Grafana"].login is True


def test_missing_key_raises(tmp_path: Path) -> None:
    projects = """
projects:
  - id: a
    title: A
    question: Is A well?
    marts: null
"""
    with pytest.raises(ValueError, match="missing key.*job_tag"):
        load_registry(_folder(tmp_path, projects=projects))


def test_extra_key_raises(tmp_path: Path) -> None:
    projects = """
projects:
  - id: a
    title: A
    question: Is A well?
    marts: null
    job_tag: a
    owner: someone
"""
    with pytest.raises(ValueError, match="extra key.*owner"):
        load_registry(_folder(tmp_path, projects=projects))


def test_empty_title_raises(tmp_path: Path) -> None:
    projects = """
projects:
  - id: a
    title: ""
    question: Is A well?
    marts: null
    job_tag: a
"""
    with pytest.raises(ValueError, match="non-empty string"):
        load_registry(_folder(tmp_path, projects=projects))


def test_duplicate_id_raises(tmp_path: Path) -> None:
    projects = """
projects:
  - id: a
    title: A
    question: Is A well?
    marts: null
    job_tag: a
  - id: a
    title: B
    question: Is B well?
    marts: null
    job_tag: b
"""
    with pytest.raises(ValueError, match="duplicate project id 'a'"):
        load_registry(_folder(tmp_path, projects=projects))


def test_duplicate_job_tag_raises(tmp_path: Path) -> None:
    projects = """
projects:
  - id: a
    title: A
    question: Is A well?
    marts: null
    job_tag: shared
  - id: b
    title: B
    question: Is B well?
    marts: null
    job_tag: shared
"""
    with pytest.raises(ValueError, match="duplicate job tag 'shared'"):
        load_registry(_folder(tmp_path, projects=projects))


def test_plain_http_href_raises(tmp_path: Path) -> None:
    tools = """
tools:
  - title: T
    icon: "▶"
    description: The T tool.
    href: http://x
documentation: []
"""
    with pytest.raises(ValueError, match="href.*https"):
        load_registry(_folder(tmp_path, tools=tools))


ALL_TAGS = ["usgs", "endurance", "platform"]


def test_missing_projects_all_covered() -> None:
    registry = load_registry(REPO / "data/portal")
    assert missing_projects(registry, ["seismic", "endurance"], ALL_TAGS) == []


def test_missing_projects_unknown_folder() -> None:
    registry = load_registry(REPO / "data/portal")
    messages = missing_projects(registry, ["seismic", "nope", "endurance"], ALL_TAGS)
    assert messages == ["marts folder 'nope' has no project in data/portal/projects.yaml"]


def test_missing_projects_unknown_tag() -> None:
    registry = load_registry(REPO / "data/portal")
    messages = missing_projects(registry, ["seismic", "endurance"], [*ALL_TAGS, "ghost"])
    assert messages == ["job tag 'ghost' has no project in data/portal/projects.yaml"]


def test_missing_projects_project_names_missing_folder() -> None:
    registry = load_registry(REPO / "data/portal")
    messages = missing_projects(registry, ["seismic"], ["usgs", "endurance", "platform"])
    assert "project 'endurance' names marts folder 'endurance', which does not exist" in messages


def test_missing_tools() -> None:
    registry = load_registry(REPO / "data/portal")
    assert missing_tools(registry, ["/dagster", "/grafana"]) == []
    assert missing_tools(registry, ["/superset"]) == [
        "ops.ofantini.com/superset has no tool in data/portal/tools.yaml"
    ]


def test_a_job_listed_twice_raises(tmp_path: Path) -> None:
    twice = MINIMAL_JOBS + MINIMAL_JOBS.split("jobs:\n")[1]
    with pytest.raises(ValueError, match="duplicate job 'j'"):
        load_registry(_folder(tmp_path, jobs=twice))


def test_missing_jobs_names_both_sides(tmp_path: Path) -> None:
    registry = load_registry(_folder(tmp_path))
    assert missing_jobs(registry, ["j"]) == []
    assert missing_jobs(registry, ["new"]) == [
        "job 'new' is not in data/portal/jobs.yaml",
        "data/portal/jobs.yaml names 'j', which is not a job",
    ]
