"""``render`` produces the portal's static pages (ADR-0063).

The tests build one small registry and one project view in memory: no fixture
file, no Dagster run. They pin the output keys, the escaping of data values,
the health lines, the footer stamp and the determinism of the bytes.
"""

from datetime import UTC, datetime

from lagom_orchestration.portal.collect import ProjectView, Report, Table
from lagom_orchestration.portal.registry import Link, Project, Registry
from lagom_orchestration.portal.render import JobHealth, render

BUILT_AT = datetime(2026, 12, 16, 21, 0, tzinfo=UTC)

XSS_TITLE = "<script>alert(1)</script>"


def _registry() -> Registry:
    project = Project(
        id="p1",
        title=XSS_TITLE,
        question="Does the portal work?",
        marts="gold",
        job_tag="portal",
    )
    tool = Link(
        title="Ops",
        description="The ops console.",
        href="https://example.com/tool",
        login=True,
    )
    doc = Link(
        title="Runbook",
        description="How to operate Lagom.",
        href="https://example.com/runbook",
        login=False,
    )
    return Registry(projects=(project,), tools=(tool,), documentation=(doc,))


def _view() -> ProjectView:
    project = Project(
        id="p1",
        title=XSS_TITLE,
        question="Does the portal work?",
        marts="gold",
        job_tag="portal",
    )
    return ProjectView(
        project=project,
        tables=(
            Table(
                name="gold_p1", description="The gold table.", href="https://example.com/gold_p1"
            ),
        ),
        reports=(
            Report(
                title="Ops guide", description="How to read it.", href="https://example.com/report"
            ),
        ),
        jobs=("job_ok", "job_fail"),
    )


def _health() -> dict[str, JobHealth]:
    return {
        "job_ok": JobHealth(datetime(2026, 12, 16, 20, 0, tzinfo=UTC), "SUCCESS"),
        "job_fail": JobHealth(None, "FAILURE"),
    }


def _rendered() -> dict[str, bytes]:
    return render([_view()], _registry(), _health(), BUILT_AT)


def test_keys() -> None:
    pages = _rendered()
    assert set(pages) == {"portal/index.html", "portal/p1.html", "portal/portal.css"}


def test_index_links_and_badges() -> None:
    index = _rendered()["portal/index.html"].decode("utf-8")
    assert '<a href="p1.html"' in index
    assert '<a href="https://example.com/report" rel="noopener">Ops guide</a>' in index
    assert '<a href="https://example.com/tool" rel="noopener">' in index
    assert '<span class="badge">login</span>' in index


def test_failed_job_and_never() -> None:
    index = _rendered()["portal/index.html"].decode("utf-8")
    assert '<p class="bad">job_fail: last success never</p>' in index
    assert "<p>job_ok: last success 2026-12-16 20:00 UTC</p>" in index


def test_escaping() -> None:
    pages = _rendered()
    index = pages["portal/index.html"].decode("utf-8")
    project_page = pages["portal/p1.html"].decode("utf-8")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in index
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in project_page
    for body in pages.values():
        text = body.decode("utf-8")
        assert "<script" not in text
        assert 'src="http' not in text
        assert 'href="http://' not in text


def test_footer_stamp() -> None:
    index = _rendered()["portal/index.html"].decode("utf-8")
    assert "Built 2026-12-16 21:00 UTC" in index


def test_determinism() -> None:
    assert _rendered() == _rendered()


def test_naive_built_at_raises() -> None:
    naive = datetime(2026, 12, 16, 21, 0)
    try:
        render([_view()], _registry(), _health(), naive)
    except ValueError:
        pass
    else:
        raise AssertionError("a naive built_at must raise ValueError")
