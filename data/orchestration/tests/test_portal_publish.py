"""The portal's build, its health, its upload and the registry's coverage (ADR-0063)."""

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from botocore.stub import Stubber
from dagster import DagsterInstance, job, op

from lagom_orchestration.dashboards import (
    CONTENT_TYPES,
    PAGE_CACHE_CONTROL,
    publish,
    s3_client,
)
from lagom_orchestration.portal.publish import PREFIX, build_portal, job_health
from lagom_orchestration.portal.registry import load_registry, missing_projects, missing_tools
from lagom_orchestration.portal.render import JobHealth

REPO = Path(__file__).resolve().parents[3]
BUILT = datetime(2026, 12, 16, 21, 0, tzinfo=UTC)
MANIFEST = {
    "nodes": {
        "model.lagom.fct_earthquakes": {
            "resource_type": "model",
            "unique_id": "model.lagom.fct_earthquakes",
            "name": "fct_earthquakes",
            "description": "One row per earthquake.",
            "fqn": ["lagom", "marts", "seismic", "fct_earthquakes"],
        }
    },
    "exposures": {
        "exposure.lagom.earthquakes": {
            "name": "earthquakes",
            "label": "Earthquakes of the last 30 days",
            "description": "The board.",
            "url": "/earthquakes.html",
            "depends_on": {"nodes": ["model.lagom.fct_earthquakes"]},
        }
    },
}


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

    registry = load_registry(REPO / "data/portal/projects.yaml", REPO / "data/portal/tools.yaml")
    folders = [p.name for p in (REPO / "data/warehouse/models/marts").iterdir() if p.is_dir()]
    tags = [(job.tags or {})[PROJECT_TAG] for job in JOBS]
    assert missing_projects(registry, folders, tags) == []
    paths = _routed_ops_paths()
    assert paths, "no path routed for ops.ofantini.com"
    assert missing_tools(registry, paths) == []


# The build ---------------------------------------------------------------------


def test_the_portal_holds_its_pages_stylesheet_and_fonts() -> None:
    health = {"usgs": JobHealth(last_success=BUILT, last_status="SUCCESS")}
    objects = build_portal(REPO, MANIFEST, {"usgs": "usgs"}, health, BUILT)
    assert {
        f"{PREFIX}index.html",
        f"{PREFIX}portal.css",
        f"{PREFIX}archivo.woff2",
        f"{PREFIX}plex-mono.woff2",
    } <= set(objects)
    index = objects[f"{PREFIX}index.html"].decode()
    assert "seismic.html" in index and "/earthquakes.html" in index
    assert "https://ops.ofantini.com/dagster/" in index
    page = objects[f"{PREFIX}seismic.html"].decode()
    assert "/docs/index.html#!/model/model.lagom.fct_earthquakes" in page
    # The same inputs give the same bytes.
    assert objects == build_portal(REPO, MANIFEST, {"usgs": "usgs"}, health, BUILT)


def test_every_portal_object_has_a_content_type() -> None:
    objects = build_portal(REPO, MANIFEST, {}, {}, BUILT)
    assert all(Path(key).suffix in CONTENT_TYPES for key in objects)


# The health --------------------------------------------------------------------


@op
def fine() -> None:
    pass


@job(name="usgs")
def succeeds() -> None:
    fine()


def test_job_health_reads_the_last_success_and_the_last_status() -> None:
    instance = DagsterInstance.ephemeral()
    assert succeeds.execute_in_process(instance=instance).success
    health = job_health(instance, ["usgs", "never_ran"])
    assert health["usgs"].last_status == "SUCCESS"
    assert health["usgs"].last_success is not None
    assert health["never_ran"] == JobHealth(last_success=None, last_status=None)


# The upload --------------------------------------------------------------------


def test_the_upload_types_each_object_by_its_extension() -> None:
    client = s3_client("bucket.invalid", "key", "secret")
    objects = {
        f"{PREFIX}index.html": b"<html></html>",
        f"{PREFIX}portal.css": b"body{}",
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
