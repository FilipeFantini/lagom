"""``render`` turns the page templates into the portal's pages (ADR-0063, ADR-0066).

The mechanism is tested with small templates and one project in memory. The repository's own
templates are rendered in CI over the fixture lake.
"""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from jinja2 import UndefinedError

from lagom_orchestration.portal.charts import Board, Drawing
from lagom_orchestration.portal.collect import ProjectView, Table
from lagom_orchestration.portal.registry import Job, Link, Project, Registry
from lagom_orchestration.portal.render import (
    duration,
    first_sentence,
    hour,
    most_common,
    render,
    when,
    words,
)
from lagom_orchestration.portal.status import Checks, JobHealth, Status, TableState

BUILT_AT = datetime(2026, 12, 16, 21, 0, tzinfo=UTC)
PROJECTS = (
    Project("quakes", "<b>Quakes</b>", "Where?", "seismic", "usgs"),
    Project("other", "Other", "What?", None, "other"),
)
REGISTRY = Registry(
    projects=PROJECTS,
    jobs=(Job("usgs", "Collect", "Asks."), Job("late", "Late", "Waits.")),
    tools=(Link("Ops", "▶", "The console.", "https://example.com/tool", True),),
    documentation=(),
)
VIEWS = (
    ProjectView(PROJECTS[0], (Table("fct_a", "One row.", "/docs/a"),), (), ("usgs",)),
    ProjectView(PROJECTS[1], (), (), ()),
)
STATUS = Status(
    jobs={"usgs": JobHealth(("SUCCESS", "FAILURE"), BUILT_AT, 61.0)},
    tables={"fct_a": TableState(7, BUILT_AT)},
    checks=Checks(3, 2),
)
BOARDS = {
    "index": Board(
        {"map": Drawing(200, 100, '<rect class="heat" />'), "long": Drawing(620, 9, "<g />")},
        {"figures": [{"place": "<i>Alaska</i>"}]},
    )
}
SCHEDULES = {"usgs": "every hour", "late": "every day"}
INDEX = """{% for job in jobs %}[{{ job.title }} {{ job.schedule }} {{ job.state }}]{% endfor %}
{{ rows('index.figures')[0].place }} {{ chart('index.map', 'A "map"') }}
{{ chart('index.long', 'x') }}
{{ checks.passed }}/{{ checks.total }} {{ built_at | when }}"""


@pytest.fixture
def pages(tmp_path: Path) -> Path:
    (tmp_path / "index.html.j2").write_text(INDEX)
    (tmp_path / "project.html.j2").write_text("generic {{ view.project.title }}")
    (tmp_path / "quakes.html.j2").write_text(
        "own {{ title }} {% for t in view.tables %}{{ t.name }} {{ t.rows }}{% endfor %}"
    )
    return tmp_path


def _render(pages: Path) -> dict[str, str]:
    made = render(pages, VIEWS, REGISTRY, SCHEDULES, STATUS, BOARDS, BUILT_AT)
    return {name: body.decode() for name, body in made.items()}


def test_a_project_gets_its_own_page_or_the_common_one(pages: Path) -> None:
    made = _render(pages)
    assert set(made) == {"index.html", "quakes.html", "other.html"}
    assert made["quakes.html"] == "own &lt;b&gt;Quakes&lt;/b&gt; | Lagom fct_a 7"
    assert made["other.html"] == "generic Other"


def test_a_job_shows_its_last_run_and_one_that_never_ran_is_not_called_working(
    pages: Path,
) -> None:
    index = _render(pages)["index.html"]
    assert "[Collect every hour failed]" in index
    assert "[Late every day unknown]" in index
    assert "2/3 16 Dec, 21:00 UTC" in index


def test_values_are_escaped_and_a_charts_marks_are_not(pages: Path) -> None:
    index = _render(pages)["index.html"]
    assert "&lt;i&gt;Alaska&lt;/i&gt;" in index
    assert '<svg class="chart" viewBox="0 0 200 100" role="img"' in index
    assert 'aria-label="A &#34;map&#34;"><rect class="heat" /></svg>' in index
    assert '<svg class="chart wide" viewBox="0 0 620 9"' in index


def test_the_same_inputs_give_the_same_bytes(pages: Path) -> None:
    assert _render(pages) == _render(pages)


def test_a_chart_on_no_page_and_a_name_that_does_not_exist_stop_the_build(pages: Path) -> None:
    (pages / "index.html.j2").write_text("{{ chart('index.map', 'x') }}")
    with pytest.raises(ValueError, match=r"on no page: \['index.long'\]"):
        _render(pages)
    (pages / "index.html.j2").write_text("{{ rows('index.figures')[0].gone }}")
    with pytest.raises(UndefinedError):
        _render(pages)


def test_a_naive_time_is_refused(pages: Path) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        render(pages, VIEWS, REGISTRY, SCHEDULES, STATUS, BOARDS, BUILT_AT.replace(tzinfo=None))


def test_a_job_without_a_schedule_in_words_stops_the_build(pages: Path) -> None:
    registry = replace(REGISTRY, jobs=(*REGISTRY.jobs, Job("new", "New", "Is new.")))
    with pytest.raises(KeyError, match="new"):
        render(pages, VIEWS, registry, SCHEDULES, STATUS, BOARDS, BUILT_AT)


def test_the_words_the_pages_use() -> None:
    assert when(None) == "not yet"
    assert [duration(s) for s in (None, 40, 150)] == ["", "40 s", "2 min"]
    assert [hour(h) for h in (0, 6, 12, 23)] == ["12 am", "6 am", "12 pm", "11 pm"]
    assert [words(["a"]), words(["a", "b"]), words("abc")] == ["a", "a and b", "a, b and c"]
    rows = [{"cause": "heat"}, {"cause": "air"}, {"cause": "wind"}, {"cause": "wind"}]
    assert most_common(rows, "cause") == ("wind", 2)
    assert most_common(rows[:2], "cause") == ("air", 1)
    assert first_sentence("Gold. One row per `city`.\nMore text. End.") == "One row per city."
