"""Build the portal's objects, published under `portal/` (ADR-0063, ADR-0066).

The last step of the `dashboards` job, after the reports and dbt's documentation, with their
bucket and credentials. It renders the boards that belong to a page, compares them with gold as
the reports are, and puts their charts and figures into the pages.

`python -m lagom_orchestration.portal.publish <repository> <directory>` writes the same files to a
directory, with no Dagster instance to read: every job then says it has not run. CI uses it.
"""

import json
import os
import sys
import tempfile
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

from lagom_orchestration.dashboards import portal_boards, render_boards
from lagom_orchestration.dbt_docs import external_loads
from lagom_orchestration.portal.charts import Board, read_board
from lagom_orchestration.portal.collect import collect
from lagom_orchestration.portal.registry import load_registry
from lagom_orchestration.portal.render import render
from lagom_orchestration.portal.status import Checks, Status

PREFIX = "portal/"
STYLES = "desk.css"
FONTS = ("archivo.woff2", "plex-mono.woff2", "plex-mono-600.woff2")


def read_manifest(path: Path) -> dict[str, object]:
    manifest: dict[str, object] = json.loads(path.read_text())
    return manifest


def draw_boards(repo: Path, environ: Mapping[str, str] = os.environ) -> dict[str, Board]:
    """Render and check the boards that have a page; return each one's charts and rows."""
    with tempfile.TemporaryDirectory(prefix="portal-") as directory:
        rendered = render_boards(repo, Path(directory), environ, portal_boards(repo), "svg")
        return {
            stem: read_board(svg.read_text(encoding="utf-8"), data.read_text(encoding="utf-8"))
            for stem, (svg, data) in rendered.items()
        }


def build_portal(
    repo: Path,
    job_tags: Mapping[str, str],
    schedules: Mapping[str, str],
    status: Status,
    boards: Mapping[str, Board],
    built_at: datetime,
) -> dict[str, bytes]:
    """Every object of the portal, checked: no page loads from another host."""
    portal = repo / "data/portal"
    registry = load_registry(portal)
    manifest = read_manifest(repo / "data/warehouse/target/manifest.json")
    pages = render(
        portal / "pages",
        collect(registry, manifest, job_tags),
        registry,
        schedules,
        status,
        boards,
        built_at,
    )
    for name, body in pages.items():
        if loads := external_loads(body.decode("utf-8")):
            raise RuntimeError(f"{name} loads from another host: {', '.join(loads)}")
    objects = {**pages, STYLES: (portal / STYLES).read_bytes()}
    objects |= {font: (portal / "fonts" / font).read_bytes() for font in FONTS}
    return {f"{PREFIX}{name}": body for name, body in objects.items()}


def main(argv: list[str], now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> int:
    if len(argv) != 2:
        print("usage: python -m lagom_orchestration.portal.publish <repository> <directory>")
        return 2
    repo, out = Path(argv[0]).resolve(), Path(argv[1])
    registry = load_registry(repo / "data/portal")
    objects = build_portal(
        repo,
        {},
        {job.name: "on a schedule" for job in registry.jobs},
        Status({}, {}, Checks()),
        draw_boards(repo),
        now(),
    )
    for key, body in objects.items():
        path = out / key.removeprefix(PREFIX)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    print(f"wrote {len(objects)} file(s) to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
