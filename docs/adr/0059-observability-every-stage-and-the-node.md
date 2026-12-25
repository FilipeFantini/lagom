# ADR-0059 — Observability: every stage of every project, and the node, in one private panel

- **Status:** Accepted, by the operator in conversation on 2026-12-05, from
  the plan this record writes down. Nothing is built yet; the phases below
  are sub-issues of
  [#197](https://github.com/FilipeFantini/lagom/issues/197) in the
  [GitHub Project](https://github.com/users/FilipeFantini/projects/2).
- **Date:** 2026-12-05
- **Decided by:** the operator, in conversation on 2026-12-05: see what ran
  and what failed at each stage, from ingestion to the pages, for every
  project and every visualization tool to come; some infrastructure metrics
  now ("today we are blind"); one panel reachable from anywhere, the phone
  included; alerts stay by e-mail so that no notification token enters the
  cluster; one e-mail per failure, and a daily digest only if it adds no
  complexity; public health shows nothing that identifies or exposes the
  operator or the infrastructure; and option A of *Alternatives*, the
  metrics stack inside the cluster, not Grafana Cloud.
- **Amends:**
  - [ADR-0033](0033-dagster-alerts-through-healthchecks.md), decisions 1 to
    3: one check per job and environment instead of one per environment, and
    the secret becomes the project's ping URL (decision 3 below).
  - [Platform](../platform.md#deliberately-absent-and-when-it-enters),
    *Infrastructure observability*: it enters now, by the operator's
    decision, instead of after the USGS showcase is published; the measure
    before adoption still holds (decision 6).
- **Amended by:** [ADR-0060](0060-one-environment-merge-to-prod.md) (2026-12-13): staging is retired, so decisions 3 and
  5 apply to prod only.
- **Built:** 2026-12-13, decisions 4, 5 and 9 (the metrics stack, Grafana,
  and the *Node* and *Overview* dashboards), with ADR-0061's alerts.
  Decision 6's measurement followed the deploy. Decisions 1 and 2 (the stage
  tags and the hourly freshness run) came next, and on 2026-12-25 decision 7
  and the *Pipelines* dashboard, with two changes. The outcome is a sample's
  value (`lagom_run_success`, 1 or 0), not a `status` label: with a label, each
  status is a series of its own and the last one of each looks current. And a
  failed push is not lost: the sensor keeps a cursor of its own, which moves only
  once the samples are stored. Decision 8 is not built.
- **Amended by:** [ADR-0061](0061-alerts-from-grafana-to-telegram.md) (2026-12-13):
  alerts go to Telegram, sent by Grafana; the requirement "Alerts by e-mail,
  no notification token in the cluster" and decisions 3, 5 and 8 are amended
  there. Healthchecks.io stays as the external dead-man's switch.
- **Revisits:** [ADR-0018](0018-pipeline-heartbeat.md)'s rejection of
  Grafana (150 MB resident, no way to reach a person): Grafana is adopted as
  a viewer only; reaching a person stays with Healthchecks.io.

## Context and problem

The only alarm is one Healthchecks.io check per environment
([ADR-0033](0033-dagster-alerts-through-healthchecks.md)). It is pinged
after a successful `usgs` run and sent `/fail` after any failed run. It
answers one question, *is this environment's pipeline healthy*, and three
gaps follow from it:

- **A check only e-mails when its state changes.** Once a failure has turned
  it down, a second failure in another job sends nothing, and the next
  successful `usgs` run clears a failure of `open_meteo_live`.
- **Silence is seen for one job only.** If the Open-Meteo, maintenance or
  dashboards schedules stop while `usgs` runs, nothing alarms
  ([runbook](../runbook.md#pipeline-heartbeat)). `dbt source freshness` is
  declared but not run on a schedule
  ([#144](https://github.com/FilipeFantini/lagom/issues/144)).
- **Nothing is visible over time.** The code location records no row
  counts, watermarks or asset checks of its own, so Dagster's UI shows that
  a step ran, not what it produced. Node CPU, memory, disk and Pod restarts
  are seen only through `kubectl top`, at one instant, by someone with the
  kubeconfig.

The pages are part of the pipeline. The earthquakes boards are drawn by dbt
Charts; the Endurance project adds stlite pages
([ADR-0057](0057-outdoor-endurance-monitor.md), decision 8), which render in
the visitor's browser. A page can fail in a way no process in the cluster
sees: it is published and then breaks when a browser loads it.

## Requirements and constraints

- **Per stage and per project.** Every stage (ingest, transform, test,
  verdict, publish) of every job reports status, duration and, where it
  applies, rows and the newest timestamp it holds. A new source, project or
  visualization tool appears without changes to the observability code,
  through metadata it already must declare (the
  [metadata contract](../data.md#metadata-contract)).
- **Alerts by e-mail, no notification token in the cluster.** Healthchecks.io
  stays the only channel. One e-mail per failure, per job.
- **"Nothing runs" is reported from outside the node,** because whatever
  lives on the node goes silent with it.
- **One private panel, reachable from a phone,** behind Cloudflare Access
  ([ADR-0030](0030-operator-uis-behind-cloudflare-access.md)), with no
  inbound port.
- **Nothing resident beyond the panel's stack,** each piece with a memory
  request, a limit and a `GOMEMLIMIT` where it is a Go program, counted by
  the [budget check](../platform.md#resource-budget). Today there are
  898 MiB under the ceiling.
- **Fail loudly.** A metric that could not be pushed fails the sensor tick
  visibly; a page that cannot be checked fails its check. No panel shows a
  default value where data is missing.
- **Public pages stay public data only** ([ADR-0056](0056-the-data-console.md),
  decision 4): no error text, logs, configuration or infrastructure metrics.

## Alternatives considered

**A. A metrics stack inside the cluster: VictoriaMetrics, two exporters and
Grafana.** VictoriaMetrics single-node is a time-series database that also
scrapes targets itself, so no separate collector runs. node-exporter reports
the node's CPU, memory, disk and network; kube-state-metrics reports Pods,
restarts and OOM kills; the kubelet reports each container's use. Grafana
reads VictoriaMetrics only. About 336 MiB of requests (estimated, not
measured). No external token. The panel goes down with the node, which the
missing pings already report. **Chosen.**

**B. Grafana Cloud's free tier, fed by an agent (Alloy).** About 100–150 MiB
resident for the agent, and the panel survives the node. Rejected: a write
token to a third party in the cluster, against the operator's "no token"
constraint, and the node's metrics held by that third party.

**C. Prometheus instead of VictoriaMetrics.** The reference. Rejected: it
uses more memory for the same series on a small node (estimate from both
projects' documentation, not measured here). VictoriaMetrics accepts the same
scrape configuration and the same query language, so the exit to Prometheus
is a swap.

**D. Grafana reading Dagster's own Postgres tables.** No push code. Rejected:
Dagster's schema is internal and changes between releases, so every upgrade
could break the panel silently; and Grafana would need a credential to both
environments' Postgres and an opening in their NetworkPolicies.

**E. No panel: Dagster's UI plus the static console.** Nothing resident.
Rejected for the infrastructure half: Dagster shows runs, not the node, and
the console is public, so it cannot show the node either.

**F. Notifications by Telegram, ntfy or Discord.** Immediate push on the
phone. Rejected by the operator: each puts a token in the cluster.

**G. A daily digest e-mailed from the cluster.** Needs an SMTP credential in
the cluster. Rejected; decision 8 builds the digest without one.

## Decision

1. **A stage contract, declared by every job and asset.** Every job carries
   the tag `lagom/project`; every asset carries `lagom/stage` (one of
   `ingest`, `transform`, `verdict`, `publish`, `maintenance`), and dbt's
   tests are its `test` stage as asset checks. Each materialization records,
   where the stage produces them, `rows` and `watermark` (the newest event
   timestamp it holds) as metadata. Metadata that cannot be measured is
   absent, never estimated. A test fails the build when a job or asset lacks
   its tags, so a new project cannot be added unobserved. The code reads the
   tags, never a source's name.
2. **Staleness is a failure, on the existing path.** Freshness limits are
   derived from each asset's schedule, and `dbt source freshness` runs on a
   schedule (#144). A stale asset or source fails a run, so it reaches the
   operator through the same e-mail as any failed run, with what is stale and
   since when.
3. **One Healthchecks.io check per job and environment.** Slug
   `lagom-<env>-<job>`, with the job's cron and a grace from its longest
   measured run. Each job pings its check on success and sends `/fail` with
   the redacted error on failure, so a check e-mails once per failure of its
   own job and is cleared only by its own job's success. Checks are pinged by
   slug through the project's ping key
   (`https://hc-ping.com/<ping-key>/<slug>`), so the secret per environment
   stays one: the ping URL without a slug, sealed as today, read from
   `HEALTHCHECKS_PING_URL`. Auto-provisioning (`?create=1`) is never used: a
   check that does not exist answers 404, which fails the sensor tick loudly
   instead of creating a check with a default schedule. Staging and prod are
   separate Healthchecks.io projects, each with its own key. ADR-0033's
   redaction, truncation, https-only and no-redirect rules stand.
4. **The metrics stack (option A) runs in its own namespace,
   `observability`,** one for both environments, each component from a
   pinned chart with declared resources: VictoriaMetrics single-node
   (30 days of retention on a local-path volume), node-exporter,
   kube-state-metrics limited to the metrics the panel uses, and Grafana.
   VictoriaMetrics scrapes the exporters, the kubelet, `cloudflared` and
   Argo CD. Its starting requests, to be replaced by measurement: 128 MiB for
   VictoriaMetrics, 32 for node-exporter, 48 for kube-state-metrics and 128
   for Grafana.
5. **Grafana is a viewer behind Access.** Served at
   `ops.ofantini.com/grafana` by a new rule in the tunnel's configuration; the
   existing Access application already covers the hostname. Grafana verifies
   the Access JWT itself (its JWT authentication, against the team's keys and
   the application's audience) and gives every authenticated user the Viewer
   role; there is no anonymous access and no local login. Its data source and
   dashboards are files from Git; nothing edited in the UI persists. Grafana
   sends no alert. A NetworkPolicy admits to Grafana only `cloudflared`, and
   to VictoriaMetrics only Grafana and the `prod` and `staging` namespaces.
6. **Measured before it stays.** After the stack runs, each component's
   memory is read with `kubectl top` over at least 24 hours, the requests
   are set from it, and [Platform](../platform.md#resource-budget) records
   the result. A component that does not fit the measured room is removed,
   not squeezed.
7. **The pipeline pushes its stage results to VictoriaMetrics.** A sensor in
   the code location, after each finished run of any job, sends one sample
   per run, step, asset and asset check, labelled by environment, project,
   job, stage and asset, with the run's end time as the sample's time:
   status, duration, `rows`, `watermark` and the time of the last successful
   materialization. Run IDs are not labels (they would grow the series
   without bound); the panel links to Dagster for a run. A push that fails
   after three attempts fails the sensor tick, as ADR-0033's pings do.
8. **The pages are checked from outside, and a digest needs no token in the
   cluster.**
   - A scheduled GitHub Actions workflow lists every report from the dbt
     *exposures* in the manifest (`dbt parse`, no connection), opens each
     public URL in a real browser and requires the page's build timestamp
     and no page error; an stlite page must also reach its rendered state.
     It pings its own check, `lagom-pages`, and sends `/fail` with the URLs
     that failed. Its ping URL is an Actions secret, outside the cluster.
     dbt Charts and stlite are checked by the same workflow, and a new tool
     is checked once its pages are exposures with a render marker.
   - After the console's health summary
     ([#153](https://github.com/FilipeFantini/lagom/issues/153)) publishes
     its data, a daily workflow reads that public data and posts the day's
     summary (runs, failures, freshness, checks) as a comment on one pinned
     issue, which GitHub e-mails to the operator. Until then, the panel's
     overview is the daily view, and Healthchecks.io's own periodic report
     can be turned on in its account settings.
9. **The panel has three dashboards, the first built for a phone:**
   *Overview* (each project's last run per stage, failures in the last
   24 hours, freshness, the node's memory and disk), *Pipelines* (runs,
   durations, rows and checks over time by project, job and stage) and
   *Node* (CPU, memory, disk, network, Pod restarts and OOM kills).

## Consequences

**Positive.**

- A failure e-mails once, names its job and stage, and stays down until that
  job succeeds; a stopped schedule is seen per job.
- What ran, what it produced and how fresh it is, by project and stage, and
  the node's state, from a phone, behind the same login as Dagster.
- A new source, project or visualization tool is observed by declaring the
  tags and exposures it already needs.
- No notification or third-party token enters the cluster.

**Negative.**

- **About 336 MiB of requests** (estimated), a third of the room under the
  ceiling, for one operator's panel.
- **The panel shares the node's fate.** When the node is down, the panel is
  too; the missing pings are what report it.
- **One Grafana reads both environments,** so staging's and prod's metrics
  sit together, labelled by environment. Staging can push samples labelled
  as prod: the panel is not a source of truth, and alerts do not depend on
  it.
- **Ten checks instead of two,** each configured by hand with its job's cron
  in Healthchecks.io's console, which must change before a schedule does (as
  the [runbook](../runbook.md#pipeline-heartbeat) already requires for one).
- **The code location gains a dependency on VictoriaMetrics:** when it is
  down, the push sensor's ticks fail and the panel has gaps. Runs and alerts
  are unaffected.
- **node-exporter reads the host's `/proc` and `/sys`,** with the host's
  network and process namespaces, as its chart sets by default.

## Risks, cost, and reversal

- **Unverified:** the memory figures (decision 6 measures them); Grafana's
  JWT authentication with the Access token behind a sub-path (checked in
  staging of the stack before the route is added: if it fails, the route is
  not published, rather than opened without a login); whether a second
  `/fail` on a check that is already down e-mails again (Healthchecks.io's
  documentation does not say; decision 3 makes it matter less, since one job
  owns each check).
- **Free plan:** 20 checks; this uses 11.
- **Cost:** no money; CI minutes for the page check and the digest.
- **Reversal:** delete the `observability` Applications and the push
  sensor; the alarm and the pipeline do not depend on them. The checks per
  job can be folded back into one per environment by restoring ADR-0033's
  sensors.
