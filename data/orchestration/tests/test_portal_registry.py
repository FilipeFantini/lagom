"""The portal registries load from the real YAML files and reject bad entries.

ADR-0063 makes CI fail when a marts folder, a job tag or an ops path has no
portal entry; these tests pin the loader and the two check functions behind it.
"""

from pathlib import Path

import pytest

from lagom_orchestration.portal.registry import load_registry, missing_projects, missing_tools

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
    description: The T tool.
    href: https://ops.ofantini.com/t/
documentation: []
"""


def _write(tmp_path: Path, name: str, content: str) -> Path:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


def test_real_registries_load() -> None:
    registry = load_registry(REPO / "data/portal/projects.yaml", REPO / "data/portal/tools.yaml")
    assert {project.id for project in registry.projects} == {"seismic", "endurance", "platform"}
    tools = {link.title: link for link in registry.tools}
    assert tools["Dagster"].login is True
    assert tools["Grafana"].login is True


def test_missing_key_raises(tmp_path: Path) -> None:
    projects = _write(
        tmp_path,
        "projects.yaml",
        """
projects:
  - id: a
    title: A
    question: Is A well?
    marts: null
""",
    )
    with pytest.raises(ValueError, match="missing key.*job_tag"):
        load_registry(projects, _write(tmp_path, "tools.yaml", MINIMAL_TOOLS))


def test_extra_key_raises(tmp_path: Path) -> None:
    projects = _write(
        tmp_path,
        "projects.yaml",
        """
projects:
  - id: a
    title: A
    question: Is A well?
    marts: null
    job_tag: a
    owner: someone
""",
    )
    with pytest.raises(ValueError, match="extra key.*owner"):
        load_registry(projects, _write(tmp_path, "tools.yaml", MINIMAL_TOOLS))


def test_empty_title_raises(tmp_path: Path) -> None:
    projects = _write(
        tmp_path,
        "projects.yaml",
        """
projects:
  - id: a
    title: ""
    question: Is A well?
    marts: null
    job_tag: a
""",
    )
    with pytest.raises(ValueError, match="non-empty string"):
        load_registry(projects, _write(tmp_path, "tools.yaml", MINIMAL_TOOLS))


def test_duplicate_id_raises(tmp_path: Path) -> None:
    projects = _write(
        tmp_path,
        "projects.yaml",
        """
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
""",
    )
    with pytest.raises(ValueError, match="duplicate project id 'a'"):
        load_registry(projects, _write(tmp_path, "tools.yaml", MINIMAL_TOOLS))


def test_duplicate_job_tag_raises(tmp_path: Path) -> None:
    projects = _write(
        tmp_path,
        "projects.yaml",
        """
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
""",
    )
    with pytest.raises(ValueError, match="duplicate job tag 'shared'"):
        load_registry(projects, _write(tmp_path, "tools.yaml", MINIMAL_TOOLS))


def test_plain_http_href_raises(tmp_path: Path) -> None:
    tools = _write(
        tmp_path,
        "tools.yaml",
        """
tools:
  - title: T
    description: The T tool.
    href: http://x
documentation: []
""",
    )
    with pytest.raises(ValueError, match="href.*https"):
        load_registry(_write(tmp_path, "projects.yaml", MINIMAL_PROJECTS), tools)


ALL_TAGS = ["usgs", "endurance", "platform"]


def test_missing_projects_all_covered() -> None:
    registry = load_registry(REPO / "data/portal/projects.yaml", REPO / "data/portal/tools.yaml")
    assert missing_projects(registry, ["seismic", "endurance"], ALL_TAGS) == []


def test_missing_projects_unknown_folder() -> None:
    registry = load_registry(REPO / "data/portal/projects.yaml", REPO / "data/portal/tools.yaml")
    messages = missing_projects(registry, ["seismic", "nope", "endurance"], ALL_TAGS)
    assert messages == ["marts folder 'nope' has no project in data/portal/projects.yaml"]


def test_missing_projects_unknown_tag() -> None:
    registry = load_registry(REPO / "data/portal/projects.yaml", REPO / "data/portal/tools.yaml")
    messages = missing_projects(registry, ["seismic", "endurance"], [*ALL_TAGS, "ghost"])
    assert messages == ["job tag 'ghost' has no project in data/portal/projects.yaml"]


def test_missing_projects_project_names_missing_folder() -> None:
    registry = load_registry(REPO / "data/portal/projects.yaml", REPO / "data/portal/tools.yaml")
    messages = missing_projects(registry, ["seismic"], ["usgs", "endurance", "platform"])
    assert "project 'endurance' names marts folder 'endurance', which does not exist" in messages


def test_missing_tools() -> None:
    registry = load_registry(REPO / "data/portal/projects.yaml", REPO / "data/portal/tools.yaml")
    assert missing_tools(registry, ["/dagster", "/grafana"]) == []
    assert missing_tools(registry, ["/superset"]) == [
        "ops.ofantini.com/superset has no tool in data/portal/tools.yaml"
    ]
