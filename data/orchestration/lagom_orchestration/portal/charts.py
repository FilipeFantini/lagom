"""Take a board's charts and figures out of its render (ADR-0066).

`dct render --format svg` draws a whole board as one SVG, each chart in a group that carries its
name, and `--format data` gives the rows each chart was drawn from. A page shows the charts in
windows of its own, so each one is cut out here and becomes an SVG by itself. The marks keep the
class names their templates gave them (`data/dashboards/templates/`): the page's stylesheet colours
them, and its script turns each `<title>` into the page's tooltip.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from xml.etree import ElementTree

SVG = "http://www.w3.org/2000/svg"
_G, _RECT, _CLIP = (f"{{{SVG}}}{tag}" for tag in ("g", "rect", "clipPath"))
ElementTree.register_namespace("", SVG)


@dataclass(frozen=True)
class Board:
    """One rendered board: each custom chart as an SVG body, and each drawn query's rows."""

    charts: Mapping[str, "Drawing"]
    rows: Mapping[str, list[dict[str, Any]]]


@dataclass(frozen=True)
class Drawing:
    width: float
    height: float
    body: str


def _drawing(name: str, group: ElementTree.Element) -> Drawing:
    clip = group.find(f".//{_CLIP}/{_RECT}")
    marks = [child for child in group.findall(_G) if child.get("clip-path")]
    if clip is None or len(marks) != 1:
        raise RuntimeError(f"chart {name}: dct's custom chart no longer has the shape expected")
    body = "".join(ElementTree.tostring(mark, encoding="unicode") for mark in marks[0])
    if not body.strip():
        raise RuntimeError(f"chart {name} drew nothing")
    width, height = float(clip.get("width", 0)), float(clip.get("height", 0))
    # dct caps a chart's height (`max_height`) and cuts what is below: whole rows go unseen.
    for mark in marks[0].iter():
        x, y = (float(mark.get(f"c{a}") or mark.get(a) or 0) for a in "xy")
        if not (0 <= x <= width and 0 <= y <= height):
            raise RuntimeError(
                f"chart {name}: a mark at {x:g},{y:g} is cut by {width:g}x{height:g}"
            )
    return Drawing(
        width,
        height,
        body.replace(f' xmlns="{SVG}"', ""),
    )


def read_board(svg: str, data: str) -> Board:
    """The board in a render's two files. A chart that failed to draw raises."""
    root = ElementTree.fromstring(svg)
    charts = {
        group.get("data-chart-id", ""): _drawing(group.get("data-chart-id", ""), group)
        for group in root.iter(_G)
        if group.get("class") == "dbt-chart" and group.get("data-chart-type") == "custom"
    }
    queries = json.loads(data)["queries"]
    return Board(charts, {name: query["rows"] for name, query in queries.items()})
