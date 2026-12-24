# Architecture Decision Records

Each ADR records one decision with lasting consequence: context, alternatives,
decision, consequences, and how to reverse it.

**Rules**

- A decision is reversed by a **new ADR that supersedes the old one**. The
  superseded ADR stays in place, marked `Superseded by ADR-NNNN`. History is
  never edited to look consistent.
- Numbering is sequential and never reused.
- Status is one of: `Proposed`, `Accepted`, `Superseded`, `Rejected`.
- Write an ADR when the decision shapes the system — not for routine choices.
  Re-introducing a practice excluded in
  [`../engineering-protocol.md`](../engineering-protocol.md) §17 requires one.

**Template:** copy [`0001-use-adrs.md`](0001-use-adrs.md) and keep its headings.

## Platform

| ADR | Title | Status |
|---|---|---|
| [0002](0002-single-node-k3s-hetzner.md) | Single-node k3s on a Hetzner CAX11 | Accepted, partially superseded by [0021](0021-k3s-packaged-components-under-git.md); the Pi as an agent node superseded by [0045](0045-streaming-from-a-raspberry-pi-outside-the-cluster.md), itself superseded by [0052](0052-streaming-leaves-the-platform.md): no Pi is part of the platform |
| [0007](0007-three-environments.md) | Three environments: dev local, staging and prod on one node | Superseded by [0060](0060-one-environment-merge-to-prod.md) (was Accepted, partially superseded by [0008](0008-postgres-for-all-layers.md), [0014](0014-develop-against-staging.md), [0015](0015-images-on-ghcr.md) and [0026](0026-dagster-one-instance-per-environment.md); lean staging by [0046](0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md); always-on confirmed by [0052](0052-streaming-leaves-the-platform.md)) |
| [0009](0009-argocd-bootstrap-and-self-management.md) | Argo CD: pinned Helm chart, app of apps, self-managed | Accepted, decision 4 superseded by [0017](0017-public-repository-from-a-snapshot.md); the headless install's rejection reversed by [0046](0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md) |
| [0010](0010-sealed-secrets.md) | Sealed Secrets for secrets in Git, key renewal off | Accepted |
| [0011](0011-memory-viability-on-4gb.md) | Memory viability on the 4 GB node, measured before M2 | Accepted, decision 3 superseded by [0016](0016-ci-ceiling-2-2-gb.md) |
| [0012](0012-cloudnative-pg.md) | CloudNativePG runs Postgres; backup mechanism chosen at its trigger | Accepted, partially superseded by [0019](0019-postgres-backup-deferred.md) |
| [0014](0014-develop-against-staging.md) | Develop against staging, with no local services | Superseded by [0060](0060-one-environment-merge-to-prod.md) (was Accepted; staging's Postgres awake for development amended by [0046](0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md)) |
| [0015](0015-images-on-ghcr.md) | Images built in CI, published privately to GHCR, promoted by digest | Accepted; promotion through staging (decision 3) amended by [0060](0060-one-environment-merge-to-prod.md): prod pins a digest built from `main` |
| [0016](0016-ci-ceiling-2-2-gb.md) | CI ceiling lowered to 2.2 GB from the measured overhead | Superseded by [0024](0024-ci-ceiling-on-the-8-gb-node.md) |
| [0019](0019-postgres-backup-deferred.md) | Postgres backup deferred until the node holds state no source can rebuild | Accepted |
| [0020](0020-move-to-the-8-gb-node.md) | Move to the 8 GB node (CAX21) for M3, pending Hetzner capacity | Accepted |
| [0021](0021-k3s-packaged-components-under-git.md) | Traefik and servicelb disabled; local-path and metrics-server managed by Argo CD | Accepted |
| [0024](0024-ci-ceiling-on-the-8-gb-node.md) | CI ceiling raised to 5.5 GB, measured on the 8 GB node | Accepted |
| [0025](0025-postgres-backup-barman-cloud-to-r2.md) | Postgres backup: the Barman Cloud plugin to Cloudflare R2, staging first | Accepted; retention checked 2026-11-05; RPO and prod retention superseded by [0027](0027-hourly-wal-archiving-and-14-day-prod-retention.md); staging's backup removed by [0046](0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md) |
| [0026](0026-dagster-one-instance-per-environment.md) | Dagster, one instance per environment, running USGS on DuckLake | Accepted, UI access superseded by [0028](0028-dagster-ui-over-the-tailnet.md), then [0030](0030-operator-uis-behind-cloudflare-access.md); heartbeat and CronJob retirement amended by [0033](0033-dagster-alerts-through-healthchecks.md); staging's Dagster and the run queue amended by [0046](0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md); one instance, prod's, by [0060](0060-one-environment-merge-to-prod.md) |
| [0027](0027-hourly-wal-archiving-and-14-day-prod-retention.md) | WAL archived hourly, prod backups kept 14 days | Accepted |
| [0028](0028-dagster-ui-over-the-tailnet.md) | Dagster's UI over the tailnet, by `tailscale serve` on the node | Superseded by [0030](0030-operator-uis-behind-cloudflare-access.md) |
| [0030](0030-operator-uis-behind-cloudflare-access.md) | ofantini.com as the domain; operator UIs at ops.ofantini.com behind Cloudflare Access | Accepted; its paths amended by [0046](0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md) |
| [0046](0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md) | Memory for streaming: a lean staging on demand, one Grafana, one run slot per environment | Accepted (#101); built; what it made for streaming (decisions 1 and 2's modes, 4, 7, 9) superseded or amended by [0047](0047-streaming-without-a-stream-processor-and-staging-on-or-off.md) and [0052](0052-streaming-leaves-the-platform.md); decisions 5, 6 and 8 stand; the lean staging removed by [0060](0060-one-environment-merge-to-prod.md) |
| [0060](0060-one-environment-merge-to-prod.md) | One environment: merge to prod, and a local DuckLake for development | Accepted; supersedes [0007](0007-three-environments.md) and [0014](0014-develop-against-staging.md), amends [0015](0015-images-on-ghcr.md) (promotion), [0026](0026-dagster-one-instance-per-environment.md), [0046](0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md) and [0059](0059-observability-every-stage-and-the-node.md) |

## Data

| ADR | Title | Status |
|---|---|---|
| [0003](0003-ingestion-split-dlt-benthos.md) | Split ingestion: dlt for batch, Redpanda Connect for events | Accepted; NATS's deferral amended by [0045](0045-streaming-from-a-raspberry-pi-outside-the-cluster.md) (proposed), and standing again since [0052](0052-streaming-leaves-the-platform.md) |
| [0004](0004-table-format.md) | Open table format: Iceberg preferred, Delta as fallback | Proposed, deferred by [0008](0008-postgres-for-all-layers.md) |
| [0005](0005-duckdb-and-postgres-roles.md) | DuckDB as compute engine, Postgres as operational spine | Accepted, partially superseded by [0008](0008-postgres-for-all-layers.md) |
| [0008](0008-postgres-for-all-layers.md) | Postgres for every layer until the lakehouse has a measured trigger | Accepted, partially superseded by [0014](0014-develop-against-staging.md) |
| [0018](0018-pipeline-heartbeat.md) | Pipeline liveness by heartbeat to Healthchecks.io | Accepted; check and Secret pass to Dagster by [0033](0033-dagster-alerts-through-healthchecks.md); its rejection of Grafana revisited by [0059](0059-observability-every-stage-and-the-node.md) and [0061](0061-alerts-from-grafana-to-telegram.md) |
| [0023](0023-sme-stack-duckdb-on-ducklake.md) | The SME stack: DuckDB on DuckLake, Postgres as catalog, data on R2 | Proposed; the dashboards' tool amended by [0040](0040-dbt-charts-for-the-dashboards.md); the dashboards reading the lake amended by [0041](0041-a-serving-layer-in-postgres-for-the-dashboards.md), and again by [0042](0042-the-dashboards-return-to-dbt-charts.md) |
| [0033](0033-dagster-alerts-through-healthchecks.md) | Dagster raises the alarm: a failure sensor and a heartbeat, both through Healthchecks.io | Accepted; decision 5 amended by [0044](0044-per-job-credentials-and-the-dashboards-publishing-path.md); staging's alarm amended by [0046](0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md); one check per job by [0059](0059-observability-every-stage-and-the-node.md), superseded by [0062](0062-healthchecks-watches-the-platform-and-pipelines-report-to-telegram.md); the check narrowed to the dead-man's switch once job failures alert from Grafana by [0061](0061-alerts-from-grafana-to-telegram.md) |
| [0040](0040-dbt-charts-for-the-dashboards.md) | The dashboards are written in dbt Charts, not Evidence | Accepted; decision 3 and the publishing path amended by [0041](0041-a-serving-layer-in-postgres-for-the-dashboards.md); the static page is the target again by [0042](0042-the-dashboards-return-to-dbt-charts.md); the publishing path and decision 5 amended by [0044](0044-per-job-credentials-and-the-dashboards-publishing-path.md) |
| [0041](0041-a-serving-layer-in-postgres-for-the-dashboards.md) | The dashboards read a serving layer in Postgres; their server is built in its own repository | Accepted; decisions 6 and 7 superseded, and 1, 3 and 8 amended, by [0042](0042-the-dashboards-return-to-dbt-charts.md); decision 4 amended by [0045](0045-streaming-from-a-raspberry-pi-outside-the-cluster.md) (proposed) and `serving` created in M6 by [0047](0047-streaming-without-a-stream-processor-and-staging-on-or-off.md), both superseded by [0052](0052-streaming-leaves-the-platform.md): `serving` is not built |
| [0042](0042-the-dashboards-return-to-dbt-charts.md) | The dashboards return to dbt Charts; the server of our own is stopped | Accepted; decision 6 settled by [0045](0045-streaming-from-a-raspberry-pi-outside-the-cluster.md) (proposed), then withdrawn by [0052](0052-streaming-leaves-the-platform.md) |
| [0043](0043-the-dashboards-filter-in-the-browser.md) | The dashboards filter in the visitor's browser: a static page drawn with Vega-Lite | Rejected; its spike's measurements stand |
| [0044](0044-per-job-credentials-and-the-dashboards-publishing-path.md) | Credentials per job, and the path the dashboards take to be published | Accepted; decisions 1 to 6 built in #80, 7 to 9 in the dashboards' render; stale-page removal limited to the producer's prefix by [0056](0056-the-data-console.md) |
| [0045](0045-streaming-from-a-raspberry-pi-outside-the-cluster.md) | The streaming showcase: a Raspberry Pi outside the cluster, NATS JetStream as the log, RisingWave measured first | Superseded by [0052](0052-streaming-leaves-the-platform.md) (was Proposed; amended by [0046](0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md) and [0047](0047-streaming-without-a-stream-processor-and-staging-on-or-off.md)) |
| [0047](0047-streaming-without-a-stream-processor-and-staging-on-or-off.md) | Streaming without a stream processor: events in Postgres, and a staging that is on or off | Superseded by [0052](0052-streaming-leaves-the-platform.md) (was Accepted, #106) |
| [0050](0050-the-pi-streaming-runtime-and-private-hub-link.md) | The Pi streaming runtime and its private link to the hub | Superseded by [0052](0052-streaming-leaves-the-platform.md) (was Proposed) |
| [0052](0052-streaming-leaves-the-platform.md) | The streaming showcase leaves the platform | Accepted; supersedes [0045](0045-streaming-from-a-raspberry-pi-outside-the-cluster.md), [0047](0047-streaming-without-a-stream-processor-and-staging-on-or-off.md) and [0050](0050-the-pi-streaming-runtime-and-private-hub-link.md), amends [0046](0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md) and [0042](0042-the-dashboards-return-to-dbt-charts.md) (decision 6) |
| [0055](0055-superset-spike.md) | Superset 6.1.0 is rejected for Lagom's dashboards | Rejected |
| [0056](0056-the-data-console.md) | The data console: one static entry point built by the pipeline | Accepted; amends [0044](0044-per-job-credentials-and-the-dashboards-publishing-path.md) (stale pages are deleted only under the producer's prefix); its index built as the portal by [0063](0063-the-portal-every-project-and-tool-one-click-away.md) |
| [0057](0057-outdoor-endurance-monitor.md) | The Outdoor Endurance Monitor: a second data project on the batch stack | Accepted; amended 2026-12-13: scope cut to models A, B and C, one Lab and the Atlas, all `dct` boards (stlite left, so it no longer amends [0042](0042-the-dashboards-return-to-dbt-charts.md), [0044](0044-per-job-credentials-and-the-dashboards-publishing-path.md) or [0056](0056-the-data-console.md), nor revisits [0043](0043-the-dashboards-filter-in-the-browser.md)), history from 2025-12-01; decision 6 amended by [0065](0065-the-endurance-study-computed-whole-every-day.md), and the Atlas and the Lab made one page by [0066](0066-each-project-a-page-with-its-finding.md) |
| [0058](0058-the-endurance-rule-set.md) | The endurance rule set: limits with sources, one engine, and what is kept | Accepted; amends [0057](0057-outdoor-endurance-monitor.md) decision 5 (the indices) and decision 4 (what is kept); decision 9's tables moved to gold by [0064](0064-every-lake-schema-is-a-layer.md) |
| [0059](0059-observability-every-stage-and-the-node.md) | Observability: every stage of every project, and the node, in one private panel | Accepted; the metrics stack, Grafana and the *Node* and *Overview* dashboards built, the pipeline's stages not yet ([#197](https://github.com/FilipeFantini/lagom/issues/197)); amends [0033](0033-dagster-alerts-through-healthchecks.md) decisions 1 to 3 (one check per job) and brings infrastructure observability forward; decisions 3 and 5 apply to prod only since [0060](0060-one-environment-merge-to-prod.md); alerts by Grafana to Telegram, its e-mail-only requirement and decisions 3, 5 and 8 amended by [0061](0061-alerts-from-grafana-to-telegram.md) |
| [0061](0061-alerts-from-grafana-to-telegram.md) | Alerts from Grafana to Telegram | Accepted; amends [0059](0059-observability-every-stage-and-the-node.md) (requirement on e-mail, decisions 3, 5 and 8) and [0033](0033-dagster-alerts-through-healthchecks.md) (the check becomes the dead-man's switch) |
| [0062](0062-healthchecks-watches-the-platform-and-pipelines-report-to-telegram.md) | Healthchecks.io watches the platform; the pipelines report to Telegram | Accepted; supersedes [0059](0059-observability-every-stage-and-the-node.md) decision 3, amends [0033](0033-dagster-alerts-through-healthchecks.md) and [0061](0061-alerts-from-grafana-to-telegram.md) decisions 4 and 5 |
| [0063](0063-the-portal-every-project-and-tool-one-click-away.md) | The portal: every project and tool one click away | Accepted; amends [0056](0056-the-data-console.md) decision 4 and the index's place and look; what the pages hold amended by [0066](0066-each-project-a-page-with-its-finding.md) |
| [0064](0064-every-lake-schema-is-a-layer.md) | Every lake schema is a layer: the endurance verdicts move to gold | Accepted; amends [0058](0058-the-endurance-rule-set.md) decision 9 (where its tables live) |
| [0065](0065-the-endurance-study-computed-whole-every-day.md) | The endurance study: a year judged whole, every day | Accepted; amends [0057](0057-outdoor-endurance-monitor.md) |
| [0066](0066-each-project-a-page-with-its-finding.md) | Each project a page that opens with its finding | Accepted; amends [0063](0063-the-portal-every-project-and-tool-one-click-away.md) decisions 2 to 4 and [0057](0057-outdoor-endurance-monitor.md) decision 8 |

## Ways of working

| ADR | Title | Status |
|---|---|---|
| [0001](0001-use-adrs.md) | Record architecture decisions in ADRs | Accepted; documentation policy refined by [0054](0054-documentation-one-place-per-fact.md) |
| [0006](0006-monorepo-layout.md) | Monorepo layout: platform, services, products | Superseded by [0053](0053-repository-layout-infra-and-data.md) |
| [0013](0013-agent-driven-development-guardrails.md) | Agent-driven development behind enforced guardrails | Accepted; rule 3 superseded and rule 2 amended by [0029](0029-agents-on-more-than-one-harness.md) |
| [0017](0017-public-repository-from-a-snapshot.md) | Publish as a new public repository from a single-commit snapshot | Accepted |
| [0029](0029-agents-on-more-than-one-harness.md) | Agents on more than one harness: one rulebook, and who may merge | Accepted; Decision 3 amended and Tucano's rejection reversed by [0032](0032-agents-in-credential-free-containers.md); Decision 4's guardrail go-ahead enforced by [0035](0035-agents-use-the-operators-scoped-token.md); Decision 4 amended by [0036](0036-the-reviewer-as-a-required-check.md); Decision 3 waived for the handoff through T3 Code by [0051](0051-handoff-to-another-provider-through-t3-code.md) |
| [0031](0031-repository-named-lagom.md) | The repository is named `lagom`; a rename to Robusta was tried and reverted | Accepted |
| [0032](0032-agents-in-credential-free-containers.md) | Agents run in containers that hold no credential, whatever runner starts them | Accepted; Decisions 2, 4 and 5 amended by [0035](0035-agents-use-the-operators-scoped-token.md) |
| [0034](0034-notion-as-the-one-documentation-space-outside-the-repo.md) | Notion is the one documentation space outside the repository | Superseded by [0054](0054-documentation-one-place-per-fact.md) (was Proposed) |
| [0035](0035-agents-use-the-operators-scoped-token.md) | Agents use the operator's repository-scoped token; an environment approval guards what reaches the cluster | Accepted; Decision 5 amended by [0036](0036-the-reviewer-as-a-required-check.md); Decisions 3 and 4 by [0038](0038-leaner-agent-gates.md); the staging mode file outside the guarded list, by [0046](0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md) |
| [0036](0036-the-reviewer-as-a-required-check.md) | The reviewer runs in CI as a required check | Accepted; Decision 6 amended by [0037](0037-the-reviewer-runs-on-sonnet.md), and by [0048](0048-dependency-and-code-scanning-for-the-public-repository.md) (a Dependabot secret, reversed by [0049](0049-the-reviewer-runs-on-dependabots-pull-requests.md)); Decisions 1, 2 and 4 by [0038](0038-leaner-agent-gates.md) |
| [0037](0037-the-reviewer-runs-on-sonnet.md) | The reviewer runs on Sonnet, to spend less of the subscription | Accepted |
| [0038](0038-leaner-agent-gates.md) | Leaner agent gates: the guarded list is the security core, and the reviewer runs less and blocks less | Accepted; the staging mode file outside the guarded list, by [0046](0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md) |
| [0048](0048-dependency-and-code-scanning-for-the-public-repository.md) | Dependency and code scanning for the public repository: Dependabot, CodeQL, pinned actions, approval for outside contributors' CI | Accepted; Decision 2 superseded by [0049](0049-the-reviewer-runs-on-dependabots-pull-requests.md) |
| [0049](0049-the-reviewer-runs-on-dependabots-pull-requests.md) | The reviewer runs on Dependabot's pull requests: the action allows `dependabot[bot]`, and no Dependabot secret | Accepted |
| [0051](0051-handoff-to-another-provider-through-t3-code.md) | Handing off to another provider through T3 Code, on the Mac | Proposed; Decision 4's roadmap read as the GitHub Project, by the 2026-11-20 amendment after [0054](0054-documentation-one-place-per-fact.md) |
| [0053](0053-repository-layout-infra-and-data.md) | Repository layout: `infra/` and `data/` | Accepted; supersedes [0006](0006-monorepo-layout.md) |
| [0054](0054-documentation-one-place-per-fact.md) | Documentation: one place per fact | Accepted |

## Site

| ADR | Title | Status |
|---|---|---|
| [0022](0022-platform-as-a-portfolio-of-architectures.md) | The platform as a portfolio of data architectures, shown on getlagom.app | Accepted, domain superseded by [0030](0030-operator-uis-behind-cloudflare-access.md); the site's home amended by [0039](0039-the-site-in-its-own-repository.md); the dashboards' tool amended by [0040](0040-dbt-charts-for-the-dashboards.md); static dashboards amended by [0041](0041-a-serving-layer-in-postgres-for-the-dashboards.md), and again by [0042](0042-the-dashboards-return-to-dbt-charts.md) |
| [0039](0039-the-site-in-its-own-repository.md) | The site at ofantini.com lives in its own repository | Accepted; decision 2's tool amended by [0040](0040-dbt-charts-for-the-dashboards.md), and where the server of the dashboards lives by [0041](0041-a-serving-layer-in-postgres-for-the-dashboards.md); decision 3 amended by [0054](0054-documentation-one-place-per-fact.md) |
