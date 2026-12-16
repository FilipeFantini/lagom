"""Load and check the portal registries (ADR-0063).

The registries are the two YAML files under ``data/portal/``: ``projects.yaml``
lists every project and ``tools.yaml`` lists the tools and the documentation.
Loading validates each entry strictly, so a malformed registry fails loudly
instead of publishing a broken page. ``missing_projects`` and ``missing_tools``
then report a marts folder, a job tag or an ops path that no entry names, so a
project or a tool cannot exist without its portal page.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_PROJECT_KEYS = frozenset({"id", "title", "question", "marts", "job_tag"})
_LINK_REQUIRED_KEYS = frozenset({"title", "description", "href"})
_LINK_ALLOWED_KEYS = _LINK_REQUIRED_KEYS | {"login"}
OPS_HOST = "https://ops.ofantini.com"


@dataclass(frozen=True)
class Project:
    """One entry of ``data/portal/projects.yaml``."""

    id: str
    title: str
    question: str
    marts: str | None
    job_tag: str


@dataclass(frozen=True)
class Link:
    """One entry of the tools or the documentation list."""

    title: str
    description: str
    href: str
    login: bool


@dataclass(frozen=True)
class Registry:
    """The validated portal registries."""

    projects: tuple[Project, ...]
    tools: tuple[Link, ...]
    documentation: tuple[Link, ...]


def _load_yaml(path: Path) -> Any:
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def _require_section(document: Any, key: str, path: Path) -> list[Any]:
    if not isinstance(document, dict):
        raise ValueError(f"{path.name}: the document is not a mapping")
    entries = document.get(key)
    if not isinstance(entries, list):
        raise ValueError(f"{path.name}: the section '{key}' is missing or not a list")
    return entries


def _check_keys(
    entry: Any,
    required: frozenset[str],
    allowed: frozenset[str],
    label: str,
    path: Path,
    index: int,
) -> None:
    if not isinstance(entry, dict):
        raise ValueError(f"{path.name}: {label} entry {index} is not a mapping")
    missing = sorted(required - entry.keys())
    if missing:
        raise ValueError(
            f"{path.name}: {label} entry {index} is missing key(s) {', '.join(missing)}"
        )
    extra = sorted(entry.keys() - allowed)
    if extra:
        raise ValueError(f"{path.name}: {label} entry {index} has extra key(s) {', '.join(extra)}")


def _require_str(entry: dict[Any, Any], key: str, label: str, path: Path, index: int) -> str:
    value = entry[key]
    if not isinstance(value, str) or not value:
        raise ValueError(
            f"{path.name}: {label} entry {index}: key '{key}' must be a non-empty string"
        )
    return value


def _parse_project(entry: Any, path: Path, index: int) -> Project:
    _check_keys(entry, _PROJECT_KEYS, _PROJECT_KEYS, "projects", path, index)
    marts: str | None = None
    if entry["marts"] is not None:
        marts = _require_str(entry, "marts", "projects", path, index)
    return Project(
        id=_require_str(entry, "id", "projects", path, index),
        title=_require_str(entry, "title", "projects", path, index),
        question=_require_str(entry, "question", "projects", path, index),
        marts=marts,
        job_tag=_require_str(entry, "job_tag", "projects", path, index),
    )


def _parse_projects(document: Any, path: Path) -> tuple[Project, ...]:
    projects: list[Project] = []
    seen_ids: set[str] = set()
    seen_tags: set[str] = set()
    for index, entry in enumerate(_require_section(document, "projects", path)):
        project = _parse_project(entry, path, index)
        if project.id in seen_ids:
            raise ValueError(f"{path.name}: duplicate project id '{project.id}' at entry {index}")
        if project.job_tag in seen_tags:
            raise ValueError(f"{path.name}: duplicate job tag '{project.job_tag}' at entry {index}")
        seen_ids.add(project.id)
        seen_tags.add(project.job_tag)
        projects.append(project)
    return tuple(projects)


def _parse_link(entry: Any, label: str, path: Path, index: int) -> Link:
    _check_keys(entry, _LINK_REQUIRED_KEYS, _LINK_ALLOWED_KEYS, label, path, index)
    href = _require_str(entry, "href", label, path, index)
    if not href.startswith("https://") and not href.startswith("/"):
        raise ValueError(
            f"{path.name}: {label} entry {index}: key 'href' must start with 'https://' or '/'"
        )
    login = entry.get("login", False)
    if not isinstance(login, bool):
        raise ValueError(f"{path.name}: {label} entry {index}: key 'login' must be a boolean")
    return Link(
        title=_require_str(entry, "title", label, path, index),
        description=_require_str(entry, "description", label, path, index),
        href=href,
        login=login,
    )


def _parse_links(document: Any, key: str, path: Path) -> tuple[Link, ...]:
    return tuple(
        _parse_link(entry, key, path, index)
        for index, entry in enumerate(_require_section(document, key, path))
    )


def load_registry(projects_path: Path, tools_path: Path) -> Registry:
    """Load and validate both registries. Any malformed entry raises ValueError."""
    projects = _parse_projects(_load_yaml(projects_path), projects_path)
    tools_document = _load_yaml(tools_path)
    return Registry(
        projects=projects,
        tools=_parse_links(tools_document, "tools", tools_path),
        documentation=_parse_links(tools_document, "documentation", tools_path),
    )


def missing_projects(
    registry: Registry, marts_folders: Iterable[str], job_tags: Iterable[str]
) -> list[str]:
    """Report folders, tags and project marts names with no matching project."""
    folders = set(marts_folders)
    tags = set(job_tags)
    named_folders = {project.marts for project in registry.projects if project.marts is not None}
    named_tags = {project.job_tag for project in registry.projects}
    messages = [
        f"marts folder '{folder}' has no project in data/portal/projects.yaml"
        for folder in sorted(folders - named_folders)
    ]
    messages += [
        f"job tag '{tag}' has no project in data/portal/projects.yaml"
        for tag in sorted(tags - named_tags)
    ]
    messages += [
        f"project '{project.id}' names marts folder '{project.marts}', which does not exist"
        for project in registry.projects
        if project.marts is not None and project.marts not in folders
    ]
    return sorted(messages)


def missing_tools(registry: Registry, routed_paths: Iterable[str]) -> list[str]:
    """Report routed ops paths that no tool's href covers."""
    hrefs = [link.href for link in registry.tools]
    messages = [
        f"ops.ofantini.com{prefix} has no tool in data/portal/tools.yaml"
        for prefix in sorted(set(routed_paths))
        if not any(href.startswith(f"{OPS_HOST}{prefix}/") for href in hrefs)
    ]
    return sorted(messages)
