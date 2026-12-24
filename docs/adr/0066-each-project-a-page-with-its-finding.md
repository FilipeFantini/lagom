# ADR-0066 — Each project a page that opens with its finding

- **Status:** Accepted
- **Date:** 2026-12-24
- **Decided by:** the operator, in conversation on 2026-12-24, from a mock-up on real data:
  - the portal and the projects share one look, that of `ofantini.com`, with the links at hand;
  - a page is understood by a lay reader first, and leads to the pipelines and the infrastructure;
  - a tooltip shows only what matters to the reader (never a latitude);
  - no written sentence may go stale, such as "six jobs, no failure";
  - a city with no good hour shows its least bad one.

  The dedicated page for the infrastructure and the mechanism below are the architect's proposal.
- **Amends:** [ADR-0063](0063-the-portal-every-project-and-tool-one-click-away.md), decisions 2, 3
  and 4 (what the pages hold; a third registry); [ADR-0057](0057-outdoor-endurance-monitor.md),
  decision 8 (the Endurance page replaces the Global Endurance Atlas).

## Context and problem

The portal of ADR-0063 reached everything, as a list of links. It had no identity and said nothing
about what the data shows. The Atlas looked like the earthquakes board, because both used
`dct`'s own chart types, and it showed the next 48 hours without any analysis of the year of
history the project had loaded.

## Requirements and constraints

- Static files built by the `dashboards` job: nothing resident on the node, no server, no new
  secret, no load from another host (ADR-0056, ADR-0063).
- Charts stay in dbt Charts ([ADR-0042](0042-the-dashboards-return-to-dbt-charts.md)): SQL over
  gold through `ref()`, a render checked against gold.
- A page is only replaced when every number on it matches gold.

## Decision

1. **One frame, one page a project.** `data/portal/pages/_desk.html.j2` holds the desk: the tools as
   icons, the windows, the bar of projects. A project with a template of its own name gets that
   page; another gets the common one (its question, reports and tables). Endurance was the first
   with its own, and Earthquakes the second.
2. **`dct` draws, the page arranges.** A chart is a `type: custom` chart: an SVG template in
   `data/dashboards/templates/` that `dct` fills with a query's rows. The job renders the board as SVG
   and as rows, checks the rows against gold, cuts each chart out and puts it in its window. The
   page's stylesheet colours it. No chart library reaches the browser.
3. **A sentence with a number or a finding is computed.** It takes both from a query's rows or from
   Dagster's records when the page is built. Written text only defines things. A name that does not
   exist stops the build, and so does a chart that no page shows.
4. **The infrastructure has a page of its own,** `platform.html`: the path of a number in four steps,
   each job's last runs, the checks, each gold table's rows and newest data. A project's page stays
   about its question. The page gives counts, times and success or failure, never an error's text
   (ADR-0056, decision 4).
5. **A third registry, `data/portal/jobs.yaml`,** says what each job does in plain words. CI fails
   when a job has no entry.
6. **The forecast starts at the reader's hour.** The page is built twice a day, so it carries 48
   hours, and a script of a few lines drops those that have passed. A forecast that is all past is
   shown faded.
7. **The reports' addresses stay.** `/earthquakes.html` and `/earthquakes_short.html` are linked and
   framed by an article on the site. The Atlas's address goes: nothing linked to it.

## Alternatives considered

- **`dct`'s own chart types and page.** Kept for the earthquakes reports. Their look is the tool's, which
  is why two projects looked alike.
- **A chart library in the page** (Vega-Lite, D3). Rejected in ADR-0043 for its size and a second
  place that draws; nothing here needs it.
- **Superset** ([#225](https://github.com/FilipeFantini/lagom/issues/225)). A server for exploring, not
  a public page. Still open, and the operator decides it after this.
- **The infrastructure on each project's page.** It repeats the same jobs and tools on every page, and
  puts them in the way of a lay reader.

## Consequences

**Positive.** Each page answers a question at the top, and its charts are not another project's. A
number is wrong only if gold is.

**Negative.**

- Templates are code of ours: a new kind of chart is an SVG template to write and test.
- `dct` cuts what passes a chart's `max_height` without a warning. The build looks for a mark outside
  its chart and fails.
- The page depends on the shape of `dct`'s SVG. Another shape after an upgrade fails the build.
- The page's look is reviewed by eye: no test sees it.
- No page reads `fct_endurance_window` any more. It stays as a tested gold table; whether it gets a
  use or is removed is open.

## Risks, cost, and reversal

- **Cost:** the Endurance page is about 620 KB of HTML before compression, and the fonts
  120 KB. One more render in the `dashboards` run: the first in prod (2026-12-24, two boards)
  took 48 seconds of the run's two minutes, and the run peaked at 737 MiB.
- **Failure:** the portal is the job's last step. A failure leaves the last pages and has already
  published the reports and the documentation.
- **Reversal:** revert the pull request; the next run publishes the earlier pages.
