# Platform

How the infrastructure under Lagom is built today: the node, the cluster, how
changes reach it, secrets, backups, environments, images, access, and the
memory budget. The data that runs on it is in [`data.md`](data.md); how to
operate it is in [`runbook.md`](runbook.md); why each choice was made, and
what it replaced, is in the ADRs ([`adr/`](adr/README.md)).

This is the part of the project the agents lead. See the [agent rules](../AGENTS.md) for how infrastructure changes are explained.

---

## Principles

1. **Ephemeral compute.** The scarce resource is resident memory, not tool
   size. Work that can run as a job starts, does its work and exits; only what
   must answer at any moment stays resident.
2. **Desired state in Git.** Argo CD reconciles managed objects with
   `main`. See [GitOps](#gitops--argo-cd) for deletion and bootstrap details.
3. **The resource budget is a contract.** Every container declares a memory
   request, a memory limit and a CPU request, and CI fails if the sum exceeds
   the ceiling ([Resource budget](#resource-budget)). The ceiling follows the
   node; the discipline does not: every resident process justifies its memory
   ([ADR-0011](adr/0011-memory-viability-on-4gb.md)).
4. **Defer with a trigger.** A piece enters when a concrete need appears, not
   because it is on a diagram
   ([Deliberately absent](#deliberately-absent-and-when-it-enters)).
5. **Nothing blocks a second developer.** Personal accounts, no shared
   credential, every change through a pull request.

## The node

| Resource | What it is |
|---|---|
| Hetzner CAX21, `lagom-shared-02` in `fsn1` | the one server: 4 ARM vCPU, 8 GB, Debian 13, no swap. It is the Kubernetes control plane and runs the one environment, prod ([ADR-0002](adr/0002-single-node-k3s-hetzner.md), [ADR-0020](adr/0020-move-to-the-8-gb-node.md), [ADR-0060](adr/0060-one-environment-merge-to-prod.md)). Its price is the one the Hetzner Console shows |
| `ofantini.com`, registered and served by Cloudflare | the public entry: the site at the apex, the portal with the reports and dbt's documentation at `lagom.ofantini.com` ([ADR-0063](adr/0063-the-portal-every-project-and-tool-one-click-away.md)), the operator's tools at `ops.ofantini.com` ([ADR-0030](adr/0030-operator-uis-behind-cloudflare-access.md)) |
| Cloudflare R2 | object storage: the lake's files, the dashboards' pages, prod's Postgres backups. One bucket per purpose |

**Outside the cluster, principle 2 does not hold yet.** The server, its
firewall, the Tailscale policy, the Cloudflare zone and its redirect rule,
Access application, R2 buckets and tokens, the Healthchecks.io checks and the
Telegram bot are created by hand, by the [runbook](runbook.md). Argo CD reconciles only what runs inside the cluster.
Terraform takes them over by its trigger (below).

The provisioning settings (image, type, firewall, labels, name) are the ones
in the runbook's [*Provision the node*](runbook.md#provision-the-node).

## Kubernetes — k3s

k3s is certified Kubernetes in one process: same API, same manifests, same
`kubectl` ([ADR-0002](adr/0002-single-node-k3s-hetzner.md)). Three of its
defaults differ from a typical cluster:

| k3s default | Here |
|---|---|
| Traefik as ingress, servicelb to publish it | **disabled**: nothing uses an ingress, and servicelb published it on the public address ([ADR-0021](adr/0021-k3s-packaged-components-under-git.md)) |
| local-path storage and metrics-server as k3s add-ons | the same components, installed by Argo CD from Git with declared resources ([ADR-0021](adr/0021-k3s-packaged-components-under-git.md)). local-path pins a volume to the node: fine with one node |
| SQLite as the datastore | kept: no high availability, so no etcd |

CoreDNS is the only component k3s still installs itself. `k3s-server` runs
with `GOMEMLIMIT=900MiB`: without a limit the Go runtime lets its heap grow to
about twice its live size ([ADR-0011](adr/0011-memory-viability-on-4gb.md)).
Secrets are encrypted in the datastore with a key on the node.

## GitOps — Argo CD

**Reconciliation** is the loop the platform rests on. Every few minutes Argo
CD compares what `main` says should exist with what runs, and changes the
cluster until they match. A manual change is undone on the next pass
(`selfHeal`); an object removed from Git is deleted (`prune`), except where an
Application sets `prune: false` on purpose (the Postgres directories, so that
removing a file never deletes a database).

**App of apps.** The Application `root` watches `infra/apps/` and creates
every Application it finds there; each one points at a directory of
`infra/` or at a pinned Helm chart. Argo CD manages itself the same way, from
[`infra/argocd/values.yaml`](../infra/argocd/values.yaml), with no Dex (login),
no notifications and its server at zero replicas: the operator uses the CLI
with `--core` ([ADR-0009](adr/0009-argocd-bootstrap-and-self-management.md),
[ADR-0046](adr/0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md)).
It reads this public repository anonymously over HTTPS, so there is no
repository credential to keep ([ADR-0017](adr/0017-public-repository-from-a-snapshot.md)).

No Application carries Argo CD's resources finalizer: deleting an Application
leaves what it created running, and a namespace made by `CreateNamespace` is
never pruned. Removing a component is therefore a merge plus a clean-up by the
operator (runbook: [*Deploy*](runbook.md#deploy)).

## Secrets — Sealed Secrets

A secret reaches Git only encrypted. `kubeseal` encrypts it on the operator's
machine with the controller's public key; only the controller in the cluster
holds the private key and turns the `SealedSecret` into a Secret. A sealed file
is bound to its name and namespace, so it cannot be replayed elsewhere
([ADR-0010](adr/0010-sealed-secrets.md)). Key renewal is off, and the key is
backed up in the operator's password manager: without it, a rebuilt cluster
cannot decrypt anything in Git.

Agents never handle a secret's value: sealing is the operator's step, and the
commands that would print or create one are denied to Claude Code
([CONTRIBUTING](../CONTRIBUTING.md#what-is-enforced-for-agents)).

## Postgres — CloudNativePG

An operator (a controller that runs a database for you) in `cnpg-system`
reconciles each committed `Cluster` object into a Postgres Pod, its volume,
Services and credentials. Roles and databases are declared in the same files
([ADR-0012](adr/0012-cloudnative-pg.md)). One `Cluster`, prod's, one
instance, PostgreSQL 18.

What it holds:

- the **DuckLake catalog**, the lake's metadata, in the database `lagom`
  ([data.md](data.md#storage--ducklake-on-r2));
- **Dagster's metadata** (run history, schedules, asset state) in the database
  `dagster` ([ADR-0026](adr/0026-dagster-one-instance-per-environment.md));
- in `lagom`, the bronze, silver and gold schemas the retired CronJobs built,
  no longer updated ([ADR-0033](adr/0033-dagster-alerts-through-healthchecks.md)).

**Credentials.** The operator generates the `lagom` owner's password into the
Secret `postgres-app`; nothing about it is committed, and a rebuild generates a
new one, so consumers read the Secret and never cache it. There is no
superuser password (`enableSuperuserAccess: false`); administration goes
through the Pod's local socket. Other logins (`dagster`, `lake_reader`) use
passwords from sealed Secrets.

**Isolation.** A NetworkPolicy on prod's namespace admits only `prod` itself
and the CloudNativePG operator, so no other namespace reaches its Postgres or
its Dagster.

## Backups

The Barman Cloud plugin runs beside the operator and adds a sidecar to prod's
Postgres Pod, which ships every closed WAL segment (the write-ahead log, the
record of every change) and a daily base backup to the bucket
`lagom-prod-backups`, kept 14 days
([ADR-0025](adr/0025-postgres-backup-barman-cloud-to-r2.md),
[ADR-0027](adr/0027-hourly-wal-archiving-and-14-day-prod-retention.md)).
cert-manager issues the TLS certificates the plugin and the operator use.

- **RPO** (how much may be lost): about one hour of writes, since a segment is
  closed at least hourly (`archive_timeout`). Pipeline data is rebuilt by a
  re-load; Dagster's run history of that hour is not.
- **Restore** into a new `Cluster` is tested (runbook:
  [*Backup and restore*](runbook.md#backup-and-restore)).
- **RTO** (how long a rebuild takes): a rebuild from Git plus a re-load took
  about 20 minutes once the server existed, in the Postgres pipeline drill ([ADR-0020](adr/0020-move-to-the-8-gb-node.md)).
  A re-load brings back the last 30 days of USGS events, the limit the operator
  accepted ([ADR-0019](adr/0019-postgres-backup-deferred.md)).

## Dagster's deployment

Dagster runs in `prod`, from a pinned Helm chart and
`infra/dagster-prod/values.yaml`
([ADR-0026](adr/0026-dagster-one-instance-per-environment.md)). Resident Pods:

- the **daemon**, which evaluates schedules and sensors and starts queued runs;
- the **code server**, which loads the code location (the image
  `lagom-orchestration`) and answers the others;
- the **webserver**, the UI.

A **run** is a Kubernetes Job the daemon creates, with the code server's image
and the Secrets its job names; it is deleted an hour after it ends, and its
history stays in Postgres. **One run at a time**, of any job
(`maxConcurrentRuns: 1`): the budget counts one run, and the
budget check fails an Application that declares a run without that limit
([ADR-0046](adr/0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md)).

The UI has no login of its own, so reaching it is the access control: it
is at `ops.ofantini.com/dagster` behind Cloudflare Access
([Access channels](#access-channels)). The jobs themselves are in
[data.md](data.md#orchestration--dagster-jobs).

## Observability

What watches the node, and how the operator hears of it
([ADR-0059](adr/0059-observability-every-stage-and-the-node.md),
[ADR-0061](adr/0061-alerts-from-grafana-to-telegram.md)). Four components in
the namespace `observability`, one Application each, from pinned charts:

| Component | What it does |
|---|---|
| **VictoriaMetrics** single-node | the time-series database. It scrapes every target itself each 30 s and keeps 30 days on a local-path volume |
| **node-exporter** | the node's CPU, memory, disk and kernel counters, read from the host's `/proc`, `/sys` and root filesystem |
| **kube-state-metrics** | the state of Pods, Deployments, StatefulSets and DaemonSets: restarts, why a container stopped, replicas wanted and available |
| **Grafana** | the panel at `ops.ofantini.com/grafana`, whose home page, *Ops*, links every operator tool; and the alert engine |

**Scraping.** VictoriaMetrics pulls `/metrics` from node-exporter,
kube-state-metrics, the kubelet and cAdvisor (each container's CPU, memory
and the node's network), `cloudflared`, Argo CD's application controller
(each Application's sync and health) and prod's Postgres (CloudNativePG's
metrics port). It finds the kubelet and the Pods through the API, under a
ClusterRole that lists nodes and Pods and reads `nodes/metrics`, nothing
more. Where a target exposes far more than is used, only the used series
are kept ([`values.yaml`](../infra/victoria-metrics/values.yaml)).
node-exporter runs in its own network namespace, so that a NetworkPolicy
applies to it; the node's network therefore comes from cAdvisor.

**Alerting.** Grafana evaluates its rules every minute against
VictoriaMetrics. A rule whose condition holds for its `for` fires; the
notification policy groups firing alerts by rule and sends one message per
group to the Telegram contact point, again when they resolve, and repeats a
lasting group every 4 hours. The bot's token and chat ID come from the
Secret `grafana-telegram`, sealed in Git, through Grafana's environment. The
rules, with each threshold and its reason, are in
[`alerting.yaml`](../infra/grafana/provisioning/alerting.yaml); what to do
for each is in the runbook
([*Observability*](runbook.md#observability)). A failed pipeline run is sent
to the same chat by Dagster itself, with its error, and a daily summary lists
each job's runs ([ADR-0062](adr/0062-healthchecks-watches-the-platform-and-pipelines-report-to-telegram.md)).

**From outside the node.** Healthchecks.io is the dead-man's switch: a
check that expects a ping, and alarms when it stops. Grafana's *Watchdog*
rule always fires, and its notification is the ping, every 5 minutes. When the
node, the cluster, Grafana or VictoriaMetrics stops, the pings stop. It is the
only alarm that survives the node, and nothing about it changes when a job or
a project is added (ADR-0062).

**Login and state.** `cloudflared` checks Access's token, then Grafana
verifies the same token (its signature against the team's keys, its issuer
and audience) and signs the user in by the e-mail in it, as a Viewer. There
is no admin user, no login form and no anonymous access. Grafana's database
is an `emptyDir`: the data source, the dashboards (*Node*, *Overview*) and
everything about alerting are files from Git, and nothing changed in the UI
survives a restart. A Viewer cannot silence an alert; a rule is paused by a
commit.

**Isolation.** The namespace admits nothing by default. Grafana admits
`cloudflared`; VictoriaMetrics admits Grafana and `prod` (ready for the
pipeline's pushes); the two exporters admit VictoriaMetrics. Two policies
open one port each to VictoriaMetrics: `cloudflared`'s metrics and prod
Postgres' metrics ([`networkpolicy.yaml`](../infra/observability/networkpolicy.yaml)).

**Memory.** 400 MiB of requests: ADR-0059's estimates, with Grafana's raised
from 128 to 192 MiB by a local measurement, all replaced by measurement on
the node after 24 hours (decision 6); see [Resource budget](#resource-budget).

## Environments

One on the node, and a local lake for development
([ADR-0060](adr/0060-one-environment-merge-to-prod.md)):

| Environment | Where | What runs there |
|---|---|---|
| `dev` | the developer's machine | dbt, dlt and the tests from local `uv` environments, on a local DuckLake: a catalog file and a data directory, no cluster, no R2 and no credential; the Open-Meteo source loads 5 cities and keeps forecasts 7 days ([CONTRIBUTING](../CONTRIBUTING.md#local-development)) |
| `prod` | namespace on the node | its Postgres (backed up), its Dagster with the UI, and the image built from `main`, pinned by digest |

A change goes from merge to prod. What catches a defect before it is the CI on
every pull request ([CONTRIBUTING](../CONTRIBUTING.md#checks)): tests, the
image's build and smoke test, the fixture lake's `dbt build` with its data
tests and reconciliations, the dashboards' render against fixture gold, the
secret scan, CodeQL and Dependabot
([ADR-0048](adr/0048-dependency-and-code-scanning-for-the-public-repository.md)).
The accepted limit: a change that passes the fixtures and breaks on real data
reaches prod. It is reversed by pinning the previous image, the data is rebuilt by
running the jobs again, prod's Postgres is [backed up](#backups), and DuckLake
keeps 7 days of snapshots (runbook: [*Deploy*](runbook.md#deploy)).

**Images are pinned by digest, by the merge itself**
([ADR-0015](adr/0015-images-on-ghcr.md), [ADR-0060](adr/0060-one-environment-merge-to-prod.md)).
When a push to `main` publishes an image, the `deploy` job of the `images`
workflow writes its `<commit sha>@<digest>` into
`infra/dagster-prod/values.yaml` with [`tools/pin_image.py`](../tools/pin_image.py)
and pushes that one-line commit to `main`; Argo CD rolls the code server onto
it. It pushes with a deploy key that the `main` ruleset lets past its rules,
kept as a secret of the `deploy` environment, which only jobs on `main` can
use. It never moves prod back to an older commit, and runs one at a time. A
merge that changes no image (infrastructure or documentation) needs no pin:
Argo CD applies it directly.
[`tools/manifest_policy.py`](../tools/manifest_policy.py) fails an Application
with an implicit `prune`, a chart not pinned to an exact version, a Git source
outside this repository, or an image without a tag or digest
([`tools/README.md`](../tools/README.md#manifest-policy-check)).

## Images and CI

One image, `ghcr.io/filipefantini/lagom-orchestration`, the Dagster code
location, built from the repository root by
[`images.yml`](../.github/workflows/images.yml) on a native arm64 runner
([`data/orchestration/Dockerfile`](../data/orchestration/Dockerfile)). It
bundles every source's code, the dbt project, dbt Charts and the boards. A pull
request builds, smoke-tests and scans it: Trivy lists every HIGH and CRITICAL
known vulnerability in the job summary and fails the build on a CRITICAL one
that has a fixed version ([`check-image.sh`](../.github/scripts/check-image.sh)).
A push to `main` runs the same checks on the image it built, and only then
publishes it, tagged with the commit SHA, and pins it in prod (above): the pull
request's build is not a required check, so this is the gate that holds. The image is multi-stage, pinned by
digest at the base, runs as UID 10001 on a read-only root filesystem, and
writes only under `/tmp` (an `emptyDir`). The first pull of a digest takes
minutes. Later runs reuse the node's copy.

The package is private: an anonymous pull is refused. Pods pull it with the
sealed `ghcr-pull` Secret of their namespace.

CI ([`ci.yml`](../.github/workflows/ci.yml)) runs on GitHub's machines and
costs nothing on the node. What each check covers, and which are required, is
in [CONTRIBUTING](../CONTRIBUTING.md#checks).

## Access channels

From most to least public. A new access request is answered by choosing one of
them, not by opening a port.

| Channel | Who | What it grants |
|---|---|---|
| **Public site, portal and reports** (`ofantini.com`, `lagom.ofantini.com`) | anyone | static pages of public data; no path to the cluster |
| **Cloudflare Access** (`ops.ofantini.com/<tool>`) | the operator; later partners | a web UI behind a login, nothing to install: Dagster at `/dagster`, Grafana at `/grafana` |
| **Tailscale** | operators | the Kubernetes API and SSH to the node |

**Tailscale** is a private network between machines (a WireGuard mesh) with
rules by identity. The node is `tag:lagom-node`: operators reach its SSH and
API ports and nothing else, and the node can reach no one. The Hetzner
firewall has **no inbound rule**, so the node has no port open to the internet
(runbook: [*Tailscale ACL*](runbook.md#tailscale-acl-and-zero-inbound-ports)).

**Cloudflare Tunnel and Access.** `cloudflared`, a Pod in the cluster, dials
out to Cloudflare and keeps the connection open; requests come back down it, so
nothing listens on the node. Access is the login in front: a one-time PIN by
e-mail to the addresses in its policy. The tools share one hostname, one path
each; what the tunnel serves is the list of rules in
[`cloudflared/config.yaml`](../infra/cloudflared/config.yaml), anything else
gets a 404, and `cloudflared` also checks the token Access signs, so a request
that skipped the login is refused ([ADR-0030](adr/0030-operator-uis-behind-cloudflare-access.md)).

**Node shell (SSH)** is not a channel but a break-glass path for the node
itself: personal accounts only, `sudo` for operators only, no root login, no
passwords, reachable only over Tailscale. Day-to-day work never needs it.

Public APIs are a future access channel. Restricting one to defined
endpoints allows authentication, request limits and narrow tokens at the
proxy. A direct database connection would expose the full SQL query engine
and its resource costs, so database access stays private.

## Resource budget

The node shows **7,741 MiB** of memory to the OS. Two budgets share it, kept
apart because they are enforced differently.

**Node overhead outside Kubernetes: 1,687 MiB** (the planning figure in
[ADR-0024](adr/0024-ci-ceiling-on-the-8-gb-node.md)). It uses resident set
size (RSS), which counts shared pages per process and errs high.

**Pod requests — the CI ceiling.**
**Ceiling enforced in CI: 5.5 GB of declared requests.** (The check reads GB
as GiB: 5,632 MiB.) The arithmetic: 7,741 visible − 1,687 outside Kubernetes
leaves ~6,050 MiB for Pods; the ceiling sits ~420 MiB under that, for k3s's
growth over days and the shims of new Pods, which requests do not count
([ADR-0024](adr/0024-ci-ceiling-on-the-8-gb-node.md)).

**How CI enforces it.** [`tools/resource_budget.py`](../tools/resource_budget.py)
renders every Application the way Argo CD does and fails if:

- any container lacks a memory request, a memory limit or a CPU request (for a
  CloudNativePG `Cluster`, whose Pods the operator creates, its
  `spec.resources` and `spec.instances` stand in, plus the backup sidecar
  declared on its `ObjectStore`);
- an Application declares run Pods with the annotation
  `lagom.dev/ephemeral-memory-request` but does not limit runs to one at a
  time;
- the total exceeds the ceiling, which it reads from the sentence above.

The total is resident requests, plus **every ephemeral job at once** (the safe
error for a memory gate: it overstates jobs whose schedules never meet), plus
an allowance for what k3s installs outside Git (CoreDNS's 70 MiB request).
CPU limits are not set: CPU is compressible, so a container over its request
runs slower rather than being killed
([engineering protocol §16.5](engineering-protocol.md#165-resource-budget-as-a-quality-gate)).

**Today: 3,426 MiB, 2,206 under the ceiling.** By component, as the check counts
them (requests in MiB; how each was set from measurement is in the ADR named):

| Component | Request | Basis |
|---|---|---|
| Argo CD: controller 384, repo-server 128, redis 32 | 544 | controller with `GOMEMLIMIT` 540MiB, limit 640; server and ApplicationSet at zero ([ADR-0009](adr/0009-argocd-bootstrap-and-self-management.md), [ADR-0046](adr/0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md)) |
| CoreDNS 70 (outside Git), metrics-server 80, local-path 64 | 214 | [ADR-0021](adr/0021-k3s-packaged-components-under-git.md) |
| Sealed Secrets controller | 32 | [ADR-0010](adr/0010-sealed-secrets.md) |
| CloudNativePG operator | 64 | `GOMEMLIMIT` 150MiB, limit 192 ([ADR-0012](adr/0012-cloudnative-pg.md)) |
| Barman Cloud plugin 32; cert-manager controller 48, cainjector 48, webhook 32 | 160 | each with `GOMEMLIMIT` ([ADR-0025](adr/0025-postgres-backup-barman-cloud-to-r2.md), [ADR-0046](adr/0046-memory-for-streaming-staging-on-demand-and-one-run-slot.md)) |
| Postgres prod: 300 + backup sidecar 64 | 364 | limit 512; `shared_buffers` 96MB, `max_connections` 25, instance manager `GOMEMLIMIT` 96MiB ([`cluster.yaml`](../infra/postgres-prod/cluster.yaml)) |
| Dagster prod: webserver 160, daemon 320, code server 320 | 800 | [ADR-0026](adr/0026-dagster-one-instance-per-environment.md); the daemon grows with uptime and is watched |
| `cloudflared` | 48 | limit 128, `GOMEMLIMIT` 100MiB ([ADR-0030](adr/0030-operator-uis-behind-cloudflare-access.md)) |
| Observability: VictoriaMetrics 128, Grafana 192, kube-state-metrics 48, node-exporter 32 | 400 | ADR-0059's starting requests, Grafana's raised from a local measurement (in its [values](../infra/grafana/values.yaml)); not measured on the node yet; each with `GOMEMLIMIT` and a limit (384, 448, 96, 64) ([Observability](#observability)) |
| Ephemeral: one Dagster run (768), the Argo CD chart's hook Job (32) | 800 | a run's limit is 1 GiB, 1.5 GiB for `open_meteo_history` (a burst over the same request); its peak on real data is in [data.md](data.md#memory-of-a-run) |
| **Total** | **3,426** | of 5,632 |

Retiring staging freed 1,708 MiB of requests (Postgres 300, Dagster 640, its
run 768; [ADR-0060](adr/0060-one-environment-merge-to-prod.md)). The room under
the ceiling is the margin the node allows, not a budget to fill (principle 3).
The observability stack took 400 MiB of it
([ADR-0059](adr/0059-observability-every-stage-and-the-node.md)), estimated
until its components are measured over 24 hours (decision 6). A new batch job
takes turns in the one run slot, so it adds no request.

## Accepted risks

- **No high availability.** One node; maintenance takes everything down. A
  choice, not an oversight; the trigger for a second server is a real client.
- **No swap, on purpose.** With swap the node does not die, it becomes slow
  enough to look dead. Capped Pod memory and a quick, explicit OOM kill are
  easier to diagnose.
- **Scaling.** Vertical is a Hetzner resize and one reboot. Horizontal needs
  etcd instead of SQLite (three nodes) and storage that is not pinned to a node.
- **Full DuckLake recovery is untested.** The Postgres-era drill tested a
  node rebuild and a database restore. The current
  [rebuild procedure](runbook.md#disaster-recovery) includes the lake files
  and their catalog. Neither a catalog restore nor a reload from USGS has
  been exercised end to end on a replacement DuckLake node.
- **Some gates hold by convention for one token.** A change to a gate waits for
  the operator's approval of the `guardrail` environment, which no agent's
  token can give, and the reviewer runs from `main`. The Mac session's token
  can, as an administrator, edit rulesets and environments; for it the gates
  hold by convention ([CONTRIBUTING](../CONTRIBUTING.md#branch-protection)).
- **Scanners find known defects, not intent.** Dependabot reports published
  vulnerabilities and CodeQL reports findings
  ([ADR-0048](adr/0048-dependency-and-code-scanning-for-the-public-repository.md));
  harmful code that looks ordinary passes both. The reviewer, and the
  operator's approval of a change to a guarded path, are what stop it reaching
  the node; since [ADR-0060](adr/0060-one-environment-merge-to-prod.md) the
  image pin is no longer a separate approval.
- **The deploy key bypasses `main`'s rules.** Whoever holds it can push
  anything to `main`, and Argo CD applies it. It is a secret of the `deploy`
  environment, restricted to jobs on `main`, so only merged, reviewed workflow
  code can use it; a leak means revoking the key in the repository's
  *Deploy keys*.

## Deliberately absent, and when it enters

| Piece | Enters when |
|---|---|
| A second server (an isolated environment, or high availability) | a real client |
| A staging environment | a change that passed CI breaks prod in a way the fixtures could not show, more than once; or a real client ([ADR-0060](adr/0060-one-environment-merge-to-prod.md)) |
| Terraform for what is outside the cluster (server, firewall, Tailscale policy, Cloudflare DNS, R2) | the next node is created or rebuilt. Deferred by the operator: the state backend is the choice that needs its ADR; existing resources are adopted with `import` ([ADR-0022](adr/0022-platform-as-a-portfolio-of-architectures.md)) |
| Log aggregation (Loki or similar) | a failure that cannot be diagnosed because the Pod and its logs are gone. Run logs are kept in Dagster ([ADR-0059](adr/0059-observability-every-stage-and-the-node.md)) |
| vmalert and Alertmanager, instead of Grafana's alerting | rules that need `promtool`'s unit tests, or alerts that must outlive Grafana ([ADR-0061](adr/0061-alerts-from-grafana-to-telegram.md)) |
| PgBouncer (a CloudNativePG `Pooler`) | the first external BI consumer: each Postgres connection costs 5–10 MB, and BI tools open many |
| Short-lived credentials (a secret store or workload identity), and the writers' credentials split by layer | a real client, or a second team on the cluster ([ADR-0044](adr/0044-per-job-credentials-and-the-dashboards-publishing-path.md) built the first part) |
| Automated secret rotation | its mechanism is chosen in an ADR; secrets are sealed by hand today ([ADR-0010](adr/0010-sealed-secrets.md)) |
| An in-cluster policy engine (Kyverno, Gatekeeper) | a second writer to the cluster besides Argo CD ([ADR-0013](adr/0013-agent-driven-development-guardrails.md)) |
| Jobs without an image of their own | GitHub announces billing for Container registry storage or bandwidth ([ADR-0015](adr/0015-images-on-ghcr.md)) |
| A GitHub account or App for agents, apart from the operator's token | a second developer, an agent action that must be attributed apart, or a runner connector that accepts an App ([ADR-0035](adr/0035-agents-use-the-operators-scoped-token.md)) |
| Per-developer RBAC | a second developer: the operator's kubeconfig is cluster-admin and is not shared |

Status of the work in progress is in the
[roadmap project](https://github.com/users/FilipeFantini/projects/2).
