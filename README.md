# Lagom

Lagom is an open-source batch data platform for running real analytics on a
single small server. Jobs ingest public data, build and reconcile warehouse
models, and publish static reports. Two projects run on it today:

- **Earthquakes:** where, how deep and how strong the earthquakes of the last
  30 days were, from the United States Geological Survey.
- **Outdoor Endurance Monitor:** when and where conditions favour running and
  cycling outdoors, from Open-Meteo's forecasts and air quality for 203 cities.

The shared platform handles deployment, scheduling, alerts and recovery. Each
data project adds its own source, models and outputs.

## Where to see it

| Where | What | Access |
|---|---|---|
| [lagom.ofantini.com](https://lagom.ofantini.com/) | The portal: each project's finding and charts, how the platform is running, and a link to every tool below ([ADR-0063](docs/adr/0063-the-portal-every-project-and-tool-one-click-away.md), [ADR-0066](docs/adr/0066-each-project-a-page-with-its-finding.md)) | public |
| [ops.ofantini.com](https://ops.ofantini.com/) | The operator's tools: Dagster (runs, schedules, asset lineage) and Grafana (the node, the alerts, a page of links) ([ADR-0030](docs/adr/0030-operator-uis-behind-cloudflare-access.md)) | Cloudflare Access login |
| Telegram | A failed run at once, a daily summary of every job's runs, and the infrastructure alerts ([ADR-0062](docs/adr/0062-healthchecks-watches-the-platform-and-pipelines-report-to-telegram.md)) | the operator |
| [ofantini.com](https://ofantini.com/projects/lagom/) | The public portfolio: the projects and the articles about the infrastructure behind them | public |

Healthchecks.io, outside the server, e-mails the operator only when the whole
platform goes silent.

## Repository layout

| Path | What it holds | Who leads |
|---|---|---|
| [`infra/`](infra/README.md) | Cluster manifests, Argo CD applications and chart values | Agents lead infrastructure and explain the mechanism |
| [`data/`](data/README.md) | Sources, warehouse models, orchestration code and report definitions | The operator leads data decisions, with options and trade-offs from agents |
| [`tools/`](tools/README.md) | Checks used in continuous integration (CI) and operational scripts | |
| [`docs/`](docs/platform.md) | Current design, operating procedures and decisions | |

See [Platform](docs/platform.md) for deployment, access and the memory
ceiling, and [Data](docs/data.md) for how a source becomes a report. The
[decision records](docs/adr/README.md) explain why the system is built this
way. The [GitHub Project](https://github.com/users/FilipeFantini/projects/2)
tracks work in progress.

## Start here

- To explore a source locally, start with the [USGS source](data/sources/usgs/README.md)
  and the [warehouse](data/warehouse/README.md). Their tests run against
  fixtures, and the models build on a local DuckLake with no cluster
  ([local development](CONTRIBUTING.md#local-development)). There is one
  deployed environment: a merged change reaches prod
  ([ADR-0060](docs/adr/0060-one-environment-merge-to-prod.md)).
- To provision or operate the cluster, follow the [runbook](docs/runbook.md).
- To make a change, start with the [contribution workflow](CONTRIBUTING.md)
  and the [repository rules](AGENTS.md).

## License

[MIT](LICENSE).
