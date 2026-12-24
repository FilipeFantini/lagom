"""Render the portal's pages from their templates (ADR-0063, ADR-0066).

A page is a Jinja template in ``data/portal/pages/``: ``index``, one for each project that has a
page of its own, and ``project`` for the rest. All extend ``_desk``, the common frame. A template
gets the registries, the status, the boards' rows (``rows('endurance.headline')``) and their charts
(``chart('endurance.by_hour', 'what it shows')``).

Every value is escaped; only a chart's own markup is not. A name that does not exist stops the
build (``StrictUndefined``). The output is deterministic: the same inputs give the same bytes.
"""

import calendar
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from markupsafe import Markup, escape

from lagom_orchestration.portal.charts import Board
from lagom_orchestration.portal.collect import ProjectView
from lagom_orchestration.portal.registry import Registry
from lagom_orchestration.portal.status import JobHealth, Status, TableState


@dataclass(frozen=True)
class JobView:
    """One job as the pages show it."""

    name: str
    title: str
    description: str
    schedule: str
    recent: tuple[str, ...]
    last_success: datetime | None
    seconds: float | None

    @property
    def last_status(self) -> str | None:
        return self.recent[-1] if self.recent else None

    @property
    def failed(self) -> bool:
        return self.last_status not in (None, "SUCCESS")

    @property
    def state(self) -> str:
        return "failed" if self.failed else "unknown" if self.last_status is None else "worked"


def when(value: datetime | None) -> str:
    return f"{value.day} {value:%b, %H:%M} UTC" if value is not None else "not yet"


def duration(seconds: float | None) -> str:
    if seconds is None:
        return ""
    return f"{seconds:.0f} s" if seconds < 90 else f"{seconds / 60:.0f} min"


def hour(value: int) -> str:
    return f"{value % 12 or 12} {'am' if value < 12 else 'pm'}"


def words(values: Iterable[object]) -> str:
    """a, b and c."""
    *start, last = [str(value) for value in values]
    return f"{', '.join(start)} and {last}" if start else last


def most_common(rows: Iterable[Mapping[str, Any]], key: str) -> tuple[Any, int]:
    """The value of `key` in most rows and how many have it; the first by name on a tie."""
    counts = Counter(row[key] for row in rows)
    return min(counts.items(), key=lambda item: (-item[1], str(item[0])))


def first_sentence(text: str) -> str:
    """The description's first sentence, without the layer's name dbt's texts start with."""
    plain = " ".join(text.replace("`", "").split()).removeprefix("Gold. ")
    return plain.split(". ")[0].rstrip(".") + "." if plain else ""


def _environment(pages: Path) -> Environment:
    environment = Environment(
        loader=FileSystemLoader(pages),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    environment.filters.update(
        when=when,
        duration=duration,
        hour=hour,
        words=words,
        most_common=most_common,
        first_sentence=first_sentence,
        month=lambda number: calendar.month_name[number],
    )
    return environment


def _measured(view: ProjectView, states: Mapping[str, TableState]) -> ProjectView:
    return replace(
        view,
        tables=tuple(
            replace(table, **asdict(states.get(table.name, TableState()))) for table in view.tables
        ),
    )


def render(
    pages: Path,
    views: Sequence[ProjectView],
    registry: Registry,
    schedules: Mapping[str, str],
    status: Status,
    boards: Mapping[str, Board],
    built_at: datetime,
) -> dict[str, bytes]:
    """Every page as ``{file name: bytes}``."""
    if built_at.tzinfo is None:
        raise ValueError("built_at must be timezone-aware")
    environment = _environment(pages)
    used: set[str] = set()

    def rows(name: str) -> list[dict[str, Any]]:
        board, _, query = name.partition(".")
        return boards[board].rows[query]

    def chart(name: str, label: str) -> Markup:
        board, _, chart_id = name.partition(".")
        drawing = boards[board].charts[chart_id]
        used.add(name)
        # Wider than a phone: the page then scrolls the chart instead of shrinking its type.
        size = "chart wide" if drawing.width > 500 else "chart"
        return Markup(
            f'<svg class="{size}" viewBox="0 0 {drawing.width:g} {drawing.height:g}" role="img" '
            f'aria-label="{escape(label)}">{drawing.body}</svg>'
        )

    measured = tuple(_measured(view, status.tables) for view in views)
    jobs = tuple(
        JobView(
            **asdict(job),
            schedule=schedules[job.name],
            **asdict(status.jobs.get(job.name, JobHealth())),
        )
        for job in registry.jobs
    )
    common = {
        "registry": registry,
        "views": measured,
        "jobs": jobs,
        "checks": status.checks,
        "built_at": built_at,
        "rows": rows,
        "chart": chart,
    }

    def page(template: str, name: str, **context: Any) -> tuple[str, bytes]:
        text = environment.get_template(f"{template}.html.j2").render(
            page=name, **common, **context
        )
        return f"{name}.html", text.encode("utf-8")

    made = [
        page(
            "index",
            "index",
            title="Lagom",
            summary="Open data, fetched, tested and drawn every day, one finding at a time.",
        )
    ]
    for view in measured:
        own = (pages / f"{view.project.id}.html.j2").is_file()
        made.append(
            page(
                view.project.id if own else "project",
                view.project.id,
                title=f"{view.project.title} | Lagom",
                summary=view.project.question,
                view=view,
            )
        )
    drawn = {f"{board}.{name}" for board in boards for name in boards[board].charts}
    if unused := sorted(drawn - used):
        raise ValueError(f"charts drawn and on no page: {unused}")
    return dict(made)
