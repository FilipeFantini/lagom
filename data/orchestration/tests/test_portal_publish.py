"""The portal's build, its upload and the registry's coverage (ADR-0063, ADR-0066)."""

import json
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from botocore.stub import Stubber

from lagom_orchestration.dashboards import (
    CONTENT_TYPES,
    PAGE_CACHE_CONTROL,
    publish,
    s3_client,
)
from lagom_orchestration.portal.publish import FONTS, PREFIX, STYLES, build_portal
from lagom_orchestration.portal.registry import (
    load_registry,
    missing_jobs,
    missing_projects,
    missing_tools,
)
from lagom_orchestration.portal.status import Checks, JobHealth, Status, TableState

REPO = Path(__file__).resolve().parents[3]
BUILT = datetime(2026, 12, 16, 21, 0, tzinfo=UTC)


# The gate: nothing exists without a link -------------------------------------


def _routed_ops_paths() -> list[str]:
    configmap = yaml.safe_load((REPO / "infra/cloudflared/config.yaml").read_text())
    config = yaml.safe_load(configmap["data"]["config.yaml"])
    paths = []
    for rule in config["ingress"]:
        if rule.get("hostname") == "ops.ofantini.com":
            match = re.fullmatch(r"\^(/[\w-]+)\(/\.\*\)\?\$", rule.get("path", ""))
            assert match, f"cannot read the routed path {rule.get('path')!r}"
            paths.append(match.group(1))
    return paths


def test_every_project_job_and_tool_has_its_link(monkeypatch: pytest.MonkeyPatch) -> None:
    """A marts folder, a job's project tag or an ops path missing from the registry fails here."""
    # The module reads the bot's credentials when it loads (ADR-0062).
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "1:test")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "0")
    from lagom_orchestration.definitions import JOBS, PROJECT_TAG

    registry = load_registry(REPO / "data/portal")
    folders = [p.name for p in (REPO / "data/warehouse/models/marts").iterdir() if p.is_dir()]
    tags = [(job.tags or {})[PROJECT_TAG] for job in JOBS]
    assert missing_projects(registry, folders, tags) == []
    assert missing_jobs(registry, [job.name for job in JOBS]) == []
    paths = _routed_ops_paths()
    assert paths, "no path routed for ops.ofantini.com"
    assert missing_tools(registry, paths) == []


# The build ---------------------------------------------------------------------


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """The repository's registries, look and common pages, with a one-line first page.

    Its own first page and the projects' pages need the boards, which need a lake: CI builds
    those from the fixture lake with `python -m lagom_orchestration.portal.publish`.
    """
    portal = tmp_path / "data/portal"
    shutil.copytree(REPO / "data/portal", portal)
    (portal / "pages/index.html.j2").write_text(
        "{% extends '_desk.html.j2' %}{% block windows %}{{ registry.jobs | length }}{% endblock %}"
    )
    for project in ("endurance", "seismic"):
        (portal / f"pages/{project}.html.j2").unlink()
    target = tmp_path / "data/warehouse/target"
    target.mkdir(parents=True)
    model = "model.lagom.fct_earthquakes"
    manifest = {
        "nodes": {
            model: {
                "resource_type": "model",
                "unique_id": model,
                "name": "fct_earthquakes",
                "description": "Gold. One row per earthquake. More.",
                "fqn": ["lagom", "marts", "seismic", "fct_earthquakes"],
            }
        },
        "exposures": {
            "exposure.lagom.earthquakes": {
                "name": "earthquakes",
                "label": "Earthquakes of the last 30 days",
                "description": "The board.",
                "url": "/earthquakes.html",
                "depends_on": {"nodes": [model]},
            }
        },
    }
    (target / "manifest.json").write_text(json.dumps(manifest))
    return tmp_path


def _build(repo: Path) -> dict[str, bytes]:
    schedules = {job.name: "every hour" for job in load_registry(repo / "data/portal").jobs}
    status = Status(
        jobs={"usgs": JobHealth(("SUCCESS", "FAILURE"), BUILT, 40.0)},
        tables={"fct_earthquakes": TableState(12345, BUILT)},
        checks=Checks(188, 187),
    )
    return build_portal(repo, {"usgs": "usgs"}, schedules, status, {}, BUILT)


def test_the_portal_holds_its_pages_stylesheet_and_fonts(repo: Path) -> None:
    objects = _build(repo)
    names = ("index", "seismic", "endurance", "platform")
    files = {f"{name}.html" for name in names} | {STYLES, *FONTS}
    assert set(objects) == {f"{PREFIX}{name}" for name in files}
    assert all(Path(key).suffix in CONTENT_TYPES for key in objects)
    # Every font and style the pages name is one of the objects.
    styles = objects[f"{PREFIX}{STYLES}"].decode()
    assert set(re.findall(r'url\("([^"]+)"\)', styles)) == set(FONTS)
    assert objects == _build(repo)


def test_every_page_links_to_every_project_and_every_tool(repo: Path) -> None:
    objects = _build(repo)
    registry = load_registry(repo / "data/portal")
    for name in ("index", "seismic", "platform"):
        page = objects[f"{PREFIX}{name}.html"].decode()
        for project in registry.projects:
            assert f'href="{project.id}.html"' in page
        for link in registry.tools + registry.documentation:
            assert f'href="{link.href}"' in page
    page = objects[f"{PREFIX}seismic.html"].decode()
    assert 'href="/earthquakes.html"' in page
    assert "/docs/index.html#!/model/model.lagom.fct_earthquakes" in page


def test_the_platform_page_says_what_failed_and_what_was_measured(repo: Path) -> None:
    page = _build(repo)[f"{PREFIX}platform.html"].decode()
    assert "Collect the earthquakes <em>failed the last time it ran.</em>" in page
    assert "187 of 188 automatic checks passed" in page
    assert "12,345" in page and "One row per earthquake." in page


def test_a_page_that_loads_from_another_host_stops_the_build(repo: Path) -> None:
    page = repo / "data/portal/pages/index.html.j2"
    page.write_text('<img src="https://example.com/a.png">')
    with pytest.raises(RuntimeError, match=r"index.html loads from another host"):
        _build(repo)


# The upload --------------------------------------------------------------------


def test_the_upload_types_each_object_by_its_extension() -> None:
    client = s3_client("bucket.invalid", "key", "secret")
    objects = {
        f"{PREFIX}index.html": b"<html></html>",
        f"{PREFIX}desk.css": b"body{}",
        f"{PREFIX}archivo.woff2": b"wOF2",
    }
    with Stubber(client) as stubber:
        for key in sorted(objects):
            stubber.add_response(
                "put_object",
                {},
                {
                    "Bucket": "b",
                    "Key": key,
                    "Body": objects[key],
                    "ContentType": CONTENT_TYPES[Path(key).suffix],
                    "CacheControl": PAGE_CACHE_CONTROL,
                },
            )
        stubber.add_response(
            "list_objects_v2",
            {"Contents": [], "KeyCount": 0},
            {"Bucket": "b", "Prefix": PREFIX, "Delimiter": "/"},
        )
        assert publish(client, "b", PREFIX, objects) == sorted(objects)
        stubber.assert_no_pending_responses()


def test_an_unknown_extension_uploads_nothing() -> None:
    client = s3_client("bucket.invalid", "key", "secret")
    with Stubber(client), pytest.raises(RuntimeError, match="no known content type"):
        publish(client, "b", PREFIX, {f"{PREFIX}notes.txt": b"x"})


def test_the_dashboards_job_builds_the_portal_after_the_docs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An asset defined but not registered never runs: the job must hold it, after `docs`."""
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "1:test")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "0")
    from dagster import AssetKey

    from lagom_orchestration.definitions import defs
    from lagom_orchestration.definitions import portal as portal_asset

    job = defs.resolve_job_def("dashboards")
    keys = job.asset_layer.executable_asset_keys
    portal = AssetKey(["dashboards", "portal"])
    assert portal in keys
    assert AssetKey(["dashboards", "docs"]) in portal_asset.asset_deps[portal]
