"""Render the portal's static pages (ADR-0063).

``render`` turns the collected views and the registries into the UTF-8 bodies
the pipeline publishes under the prefix ``portal/``: the index, one page per
project and the stylesheet. Every value that comes from data goes through
``html.escape`` with quoting, hrefs included, so a registry entry or a
manifest description can never inject markup. The output is deterministic:
the same inputs give the same bytes, with the data iterated in order.
"""

import html
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from lagom_orchestration.portal.collect import ProjectView
from lagom_orchestration.portal.registry import Link, Registry

PORTAL_CSS = """\
@font-face {
  font-family: "Archivo";
  src: url("archivo.woff2") format("woff2");
  font-display: swap;
}

@font-face {
  font-family: "IBM Plex Mono";
  src: url("plex-mono.woff2") format("woff2");
  font-display: swap;
}

body {
  margin: 0;
  background: #f2ead6;
  color: #17252b;
  font-family: "Archivo", system-ui, sans-serif;
}

h1, h2, h3 {
  color: #263f43;
}

a {
  color: #263f43;
}

.top, footer, .badge, table {
  font-family: "IBM Plex Mono", ui-monospace, monospace;
}

.top {
  padding: 12px 16px;
  border-bottom: 1px solid #17252b22;
}

.top .dot {
  color: #df4c36;
}

.top .sub {
  color: #263f43;
}

main {
  max-width: 60rem;
  margin: auto;
  padding: 0 16px;
}

.cards {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(16rem, 1fr));
  gap: 1rem;
}

.card {
  background: #fbf7ec;
  border: 1px solid #17252b22;
  border-radius: 4px;
  padding: 12px 16px;
}

.bad {
  color: #df4c36;
}

.badge {
  display: inline-block;
  border: 1px solid #17252b22;
  border-radius: 3px;
  padding: 0 6px;
  font-size: 0.8rem;
}

table {
  border-collapse: collapse;
  width: 100%;
}

th, td {
  border: 1px solid #17252b22;
  padding: 6px 10px;
  text-align: left;
}

footer {
  padding: 16px;
  margin-top: 2rem;
}
"""

_WHEN = "%Y-%m-%d %H:%M UTC"


@dataclass(frozen=True)
class JobHealth:
    """One job's Dagster state: the last success time and the last run status.

    ``last_status`` is a Dagster run status name such as ``"SUCCESS"`` or
    ``"FAILURE"``, or ``None`` when the job never ran.
    """

    last_success: datetime | None
    last_status: str | None


def _escape(value: str) -> str:
    return html.escape(value, quote=True)


def _anchor(href: str, label: str) -> str:
    """An HTML anchor; external https links also get ``rel="noopener"``."""
    rel = ' rel="noopener"' if href.startswith("https://") else ""
    return f'<a href="{_escape(href)}"{rel}>{_escape(label)}</a>'


def _when(info: JobHealth) -> str:
    if info.last_success is None:
        return "never"
    return f"{info.last_success:%Y-%m-%d %H:%M} UTC"


def _failed(info: JobHealth) -> bool:
    return info.last_status == "FAILURE" or info.last_success is None


def _page(title: str, body: str, built_at: datetime) -> str:
    stamp = f"{built_at:%Y-%m-%d %H:%M}"
    lines = [
        "<!doctype html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{_escape(title)}</title>",
        '<link rel="stylesheet" href="portal.css">',
        "</head>",
        "<body>",
        '<header class="top"><a href="index.html">lagom<span class="dot">.</span>ofantini.com</a> '
        '<span class="sub">portal</span></header>',
        "<main>",
        body,
        "</main>",
        "<footer>Built " + stamp + " UTC from the dbt manifest and Dagster's runs. "
        "Live state: Dagster and Grafana, behind a login.</footer>",
        "</body>",
        "</html>",
    ]
    return "\n".join(lines) + "\n"


def _link_card(link: Link) -> str:
    badge = ' <span class="badge">login</span>' if link.login else ""
    return (
        '<article class="card">'
        f"<h3>{_anchor(link.href, link.title)}{badge}</h3>"
        f"<p>{_escape(link.description)}</p>"
        "</article>"
    )


def _project_card(view: ProjectView, health: Mapping[str, JobHealth]) -> str:
    project = view.project
    parts = [
        f"<h3>{_anchor(f'{project.id}.html', project.title)}</h3>",
        f"<p>{_escape(project.question)}</p>",
    ]
    if view.reports:
        items = "".join(f"<li>{_anchor(report.href, report.title)}</li>" for report in view.reports)
        parts.append(f'<ul class="reports">{items}</ul>')
    for job in view.jobs:
        info = health.get(job, JobHealth(None, None))
        cls = ' class="bad"' if _failed(info) else ""
        parts.append(f"<p{cls}>{_escape(job)}: last success {_when(info)}</p>")
    return f'<article class="card">{"".join(parts)}</article>'


def _section(name: str, cards: Sequence[str]) -> str:
    if not cards:
        return ""
    joined = "\n".join(cards)
    return f'<section>\n<h2>{name}</h2>\n<div class="cards">\n{joined}\n</div>\n</section>'


def _index(
    views: Sequence[ProjectView], registry: Registry, health: Mapping[str, JobHealth]
) -> str:
    projects = _section("Projects", [_project_card(view, health) for view in views])
    tools = _section("Tools", [_link_card(link) for link in registry.tools])
    docs = _section("Documentation", [_link_card(link) for link in registry.documentation])
    return "\n".join(
        [
            "<h1>Lagom</h1>",
            '<p class="lead">Every project, report, table and tool, one click away.</p>',
            projects,
            tools,
            docs,
        ]
    )


def _project_page(view: ProjectView, health: Mapping[str, JobHealth]) -> str:
    project = view.project
    parts = [
        '<p><a href="index.html">All projects</a></p>',
        f"<h1>{_escape(project.title)}</h1>",
        f'<p class="question">{_escape(project.question)}</p>',
    ]
    if view.reports:
        items = "".join(
            f"<li>{_anchor(report.href, report.title)} &mdash; {_escape(report.description)}</li>"
            for report in view.reports
        )
        parts.append(f"<section>\n<h2>Reports</h2>\n<ul>{items}</ul>\n</section>")
    else:
        parts.append("<section>\n<h2>Reports</h2>\n<p>No report yet.</p>\n</section>")
    if view.tables:
        items = "".join(
            f"<li>{_anchor(table.href, table.name)} &mdash; {_escape(table.description)}</li>"
            for table in view.tables
        )
        parts.append(f"<section>\n<h2>Tables</h2>\n<ul>{items}</ul>\n</section>")
    else:
        parts.append("<section>\n<h2>Tables</h2>\n<p>No table.</p>\n</section>")
    rows = ["<tr><th>Job</th><th>Last success</th><th>Last run</th></tr>"]
    for job in view.jobs:
        info = health.get(job, JobHealth(None, None))
        status = _escape(info.last_status) if info.last_status else "&mdash;"
        rows.append(f"<tr><td>{_escape(job)}</td><td>{_when(info)}</td><td>{status}</td></tr>")
    parts.append("<section>\n<h2>Jobs</h2>\n<table>\n" + "\n".join(rows) + "\n</table>\n</section>")
    return "\n".join(parts)


def render(
    views: Sequence[ProjectView],
    registry: Registry,
    health: Mapping[str, JobHealth],
    built_at: datetime,
) -> dict[str, bytes]:
    """Render every portal page as UTF-8 bytes under the ``portal/`` prefix."""
    if built_at.tzinfo is None:
        raise ValueError("built_at must be timezone-aware")
    pages = {"portal/index.html": _page("Lagom", _index(views, registry, health), built_at)}
    for view in views:
        pages[f"portal/{view.project.id}.html"] = _page(
            view.project.title, _project_page(view, health), built_at
        )
    pages["portal/portal.css"] = PORTAL_CSS
    return {name: body.encode("utf-8") for name, body in pages.items()}
