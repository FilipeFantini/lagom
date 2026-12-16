# ADR-0063 — The portal: every project and tool one click away

- **Status:** Accepted
- **Date:** 2026-12-16
- **Decided by:** the operator, in conversation on 2026-12-16:
  - everything Lagom offers is reached by clicking, starting at
    `ofantini.com`, and nothing is remembered: no path, no address;
  - what needs access control is behind Cloudflare Access already, so it is
    linked like everything else;
  - the portal is simple, looks like the site, and every item is one click
    away;
  - lineage from end to end: the source, the tables, the reports;
  - the console of ADR-0056 is built first. Superset waits (#225).
- **Amends:** [ADR-0056](0056-the-data-console.md): decision 4's "the first
  version adds no route to `ops.ofantini.com`" (the portal links the tools),
  and its index's place and look (below). Its decisions 1, 2, 3, 5 and 6
  stand.

## Context and problem

Lagom's parts are reached one by one: the reports by their file names at
`lagom.ofantini.com`, dbt's documentation at `/docs/`, Dagster and Grafana at
`ops.ofantini.com/<tool>`. Remembering them gets harder with every project.
ADR-0056 planned a console, but kept the operator's tools out of it and left
its look open.

## Requirements and constraints

- One entry: `ofantini.com` links to the portal, and the portal links to
  everything else.
- Deterministic: nothing exists without a link. A project, a report, a job or
  a tool that the portal does not list fails CI, rather than being remembered.
- Nothing resident on the node, no new secret (ADR-0056).
- Public pages carry public data only. A tool behind Access is a link, and
  its page asks for the login.
- The site's look: its palette and its two typefaces.

## Decision

1. **The portal is the index of `lagom.ofantini.com`.** Its pages are written
   under the prefix `portal/` (ADR-0056, decision 3): `portal/index.html` and
   one page per project. The zone's redirect rule for `/`, which today sends
   visitors to `docs/index.html`, sends them to `portal/index.html`.
2. **The index lists four things:**
   - **Projects:** each project's question, its reports, and its health (the
     last success of each of its jobs).
   - **Tools:** Dagster and Grafana, marked as needing a login.
   - **Documentation:** dbt's site, with its lineage, the repository, the
     decision records and the runbook.
   - **The site,** `ofantini.com`.
3. **A project page** lists its reports, its gold tables with their
   descriptions, and its jobs with their last run. Each table links to its
   page in dbt's documentation, where the lineage runs from the source to the
   reports, which are dbt exposures.
4. **One registry, checked in CI.** `data/portal/projects.yaml` names each
   project: its id, its title, its question, its folder under
   `models/marts/` and its job tag (`lagom/project`). `data/portal/tools.yaml`
   names each tool: its title, its address and whether it needs a login.
   CI fails when:
   - a folder under `marts/` or a job's project tag is not in the registry;
   - a path routed for `ops.ofantini.com` in `infra/cloudflared/config.yaml`
     is not in the tools.
   
   Everything else (tables, reports, jobs) is read from the dbt manifest and
   Dagster's definitions, so it appears without a change here.
5. **Built twice a day, in the `dashboards` job** (ADR-0056, decision 1),
   after the reports and dbt's documentation: the structure changes only with
   code, and each page states when it was built. Live state is one click away,
   in Dagster and Grafana.
6. **The site's look, served from Lagom's bucket.** The portal uses the site's
   palette and its typefaces, Archivo and IBM Plex Mono, both under the SIL
   Open Font License. The font files are committed with their licence and
   published beside the pages. The portal loads nothing from another host, and
   the CI check that rejects external loads on the reports applies to it.
7. **The site links the portal and the tools.** That is the site's own
   decision, in its repository: its rule against infrastructure host names
   gets an exception for hosts under `ofantini.com` behind Access.

## Consequences

**Positive.** One click from the site reaches any project, report, table and
tool. A new project is one registry entry, and CI says when one is missing.

**Negative.**

- The `dashboards` job grows by one step. A failure there fails the job. The
  reports and the documentation are uploaded first.
- Two registry files to keep. CI makes forgetting them fail, not drift.
- The site's look is copied, not shared. A change of palette on the site is
  repeated here by hand.

## Risks, cost, and reversal

- **Cost:** a few seconds and megabytes in the `dashboards` run, about
  50 KB of fonts in the bucket. No resident memory.
- **Reversal:** remove the step and the `portal/` prefix, and point the
  redirect back to `docs/index.html`.
