"""The platform's Dagster code location (ADR-0026).

Every source's assets plus the dbt project, whose models become assets
downstream of the sources they read. One job loads and builds the earthquakes,
twice a day; two load and build the Open-Meteo weather, one every two hours (which also judges
the new forecast issue, ADR-0058) and one daily for its history (ADR-0057); another keeps
DuckLake compact, daily; and a last renders the dashboards and publishes them, with dbt's
documentation, after each successful earthquake run (lagom_orchestration/dashboards.py). Two
sensors raise the alarm through Healthchecks.io (lagom_orchestration/alarm.py).

Paths are relative to the repository layout, which the image keeps under /app.
"""

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dagster import (
    AssetExecutionContext,
    AssetKey,
    AssetSelection,
    AssetSpec,
    DefaultScheduleStatus,
    Definitions,
    MaterializeResult,
    OpExecutionContext,
    ScheduleDefinition,
    asset,
    define_asset_job,
    in_process_executor,
    job,
    multi_asset,
    op,
)
from dagster_dbt import DbtCliResource, DbtProject, build_dbt_asset_selection, dbt_assets
from data.sources.open_meteo.assets import (
    RESTART_TAG,
    open_meteo_history_bronze,
    open_meteo_live_bronze,
)
from data.sources.usgs.assets import usgs_events

from lagom_orchestration.alarm import JobLike, build_alarm_sensors
from lagom_orchestration.dashboards import build_render_trigger, run_docs, run_portal, run_reports
from lagom_orchestration.endurance.study import STUDY_ASSETS, store_study
from lagom_orchestration.environment import open_meteo_policy
from lagom_orchestration.freshness import check_source_freshness
from lagom_orchestration.lake import attach_lake, grant_reader_access, retain_and_compact
from lagom_orchestration.memory import log_memory_peak
from lagom_orchestration.observability import (
    PROJECT_TAG,
    STAGE_TAG,
    WarehouseTranslator,
    off_step_checks,
    warehouse_events,
)
from lagom_orchestration.portal.publish import build_portal, draw_boards
from lagom_orchestration.portal.status import (
    Status,
    check_counts,
    cron_words,
    job_health,
    table_states,
)
from lagom_orchestration.stage_metrics import build_stage_metrics_sensor
from lagom_orchestration.verdicts import store_issue_verdicts

REPO = Path(__file__).resolve().parents[3]
WAREHOUSE = REPO / "data" / "warehouse"
# The image's root filesystem is read-only: dbt writes only under /tmp.
DBT_TARGET_PATH = Path("/tmp/dbt-target")

warehouse_project = DbtProject(project_dir=WAREHOUSE, profiles_dir=WAREHOUSE, target="lake")


# A run tagged with this set to "true" rebuilds the incremental models whole
# (`dbt build --full-refresh`), the one operation that needs more memory than a run has. No job
# or schedule sets it: it is for a run launched by hand with a larger limit.
FULL_REFRESH_TAG = "lagom/dbt-full-refresh"


def dbt_build_args(tags: Mapping[str, str]) -> list[str]:
    """The arguments of the `dbt build` a run makes: whole only if the run is tagged so.

    The Open-Meteo history's restart tag (RESTART_TAG) rebuilds whole too, on its own: the
    restart drops bronze's rows from before the new start, and an incremental build would
    keep them in `fct_conditions_hourly`, which only adds and replaces keys. One tag, so a
    restart cannot be launched without the rebuild it needs. Right after a restart the table
    holds only that run's load, so the rebuild fits the normal run Pod.
    """
    whole = tags.get(FULL_REFRESH_TAG) == "true" or tags.get(RESTART_TAG) == "true"
    return ["build", "--full-refresh"] if whole else ["build"]


@dbt_assets(
    manifest=warehouse_project.manifest_path,
    project=warehouse_project,
    dagster_dbt_translator=WarehouseTranslator(),
)
def warehouse(context: AssetExecutionContext, dbt: DbtCliResource) -> Iterator[Any]:
    """`dbt build`: silver and gold with their tests and reconciliations."""
    args = dbt_build_args(context.run.tags)
    skipped_checks = off_step_checks(context)
    if skipped_checks:
        args.extend(["--exclude", *skipped_checks])
    invocation = dbt.cli(args, context=context, target_path=DBT_TARGET_PATH)
    yield from warehouse_events(context, invocation)
    # The last step of a usgs or Open-Meteo run that loaded rows: the run's peak, dbt's included.
    log_memory_peak(context)


# Two runs of this job must never overlap: both would read dlt's cursor and
# write it back. The tag is limited to one run at a time in the instance's
# run queue (infra/dagster-prod/values.yaml).
PIPELINE_TAG = {"lagom/pipeline": "usgs"}

# The memory of each run's Pod. Without this, a run inherits the code server's
# resources, and a run needs more than twice what the code server does
# (docs/platform.md, Resource budget). Dagster applies a run's tags over the code
# location's configuration: a resource figure replaces the code server's, a
# list (the environment) is added to it. The request is also declared on
# prod's Application (lagom.dev/ephemeral-memory-request) for the
# budget check; tests/test_definitions.py fails if they differ. The limit is a burst over
# the request, for the one run the queue admits at a time: `open_meteo_live` peaked at
# 980 MiB of a 1 GiB limit on 2026-12-24 and the maintenance at 957 MiB on 12-08, while the
# node had about 3.2 GiB free.
RUN_RESOURCES = {"requests": {"cpu": "50m", "memory": "768Mi"}, "limits": {"memory": "1536Mi"}}


def _secret_env(name: str, secret: str, key: str) -> dict[str, Any]:
    return {"name": name, "valueFrom": {"secretKeyRef": {"name": secret, "key": key}}}


# The credentials of the jobs that write the lake (ADR-0044): the catalog's
# owner, the R2 write token, and the variables dlt and dbt build from them.
# They are here, not in the code server's environment, so a job that needs
# fewer gets fewer. Secrets are per namespace: the name resolves to the Secret
# of the run's own namespace. What is not secret (the bucket) stays in the
# environment's values.yaml. Kubernetes expands $(NAME) only from
# variables defined earlier in the same list, and dagster-k8s puts these after
# the code server's, so every reference below is to a variable above it.
WRITER_ENV = [
    # The catalog's owner. Its password, from the Secret CloudNativePG generates, stays in a
    # variable of its own that libpq reads, so no connection string below holds it and no
    # error that repeats one can show it (#143). `postgres-rw` is CloudNativePG's read-write
    # Service of the cluster `postgres`, in the Pod's own namespace.
    _secret_env("PGPASSWORD", "postgres-app", "password"),
    {"name": "PG_URI", "value": "postgresql://lagom@postgres-rw:5432/lagom"},
    _secret_env("LAGOM_R2_ACCESS_KEY_ID", "r2-lake", "ACCESS_KEY_ID"),
    _secret_env("LAGOM_R2_SECRET_ACCESS_KEY", "r2-lake", "ACCESS_SECRET_KEY"),
    _secret_env("LAGOM_R2_ENDPOINT", "r2-lake", "ENDPOINT"),
    # dlt's DuckLake destination.
    {"name": "DESTINATION__DUCKLAKE__CREDENTIALS__CATALOG", "value": "$(PG_URI)"},
    {
        "name": "DESTINATION__DUCKLAKE__CREDENTIALS__STORAGE__CREDENTIALS__AWS_ACCESS_KEY_ID",
        "value": "$(LAGOM_R2_ACCESS_KEY_ID)",
    },
    {
        "name": "DESTINATION__DUCKLAKE__CREDENTIALS__STORAGE__CREDENTIALS__AWS_SECRET_ACCESS_KEY",
        "value": "$(LAGOM_R2_SECRET_ACCESS_KEY)",
    },
    {
        "name": "DESTINATION__DUCKLAKE__CREDENTIALS__STORAGE__CREDENTIALS__ENDPOINT_URL",
        "value": "$(LAGOM_R2_ENDPOINT)",
    },
    # The same lake for dbt's `lake` target and the maintenance job.
    {"name": "LAGOM_LAKE_CATALOG", "value": "ducklake:postgres:$(PG_URI)?sslmode=require"},
]
RUN_TAGS = {
    **PIPELINE_TAG,
    "dagster-k8s/config": {"container_config": {"resources": RUN_RESOURCES, "env": WRITER_ENV}},
}

usgs_job = define_asset_job(
    "usgs",
    selection=AssetSelection.groups("usgs").downstream(),
    tags={**RUN_TAGS, PROJECT_TAG: "usgs"},
)

# The Open-Meteo jobs (ADR-0057) have a tag value of their own, `open_meteo`, limited to
# one run in the run queue like `usgs`: the live and the history run
# both read dlt's pipeline state of the same pipeline and save it back, so they must
# not overlap either. The one-run-at-a-time limit of the whole queue still holds, so
# they take turns with `usgs` in the same slot and the node's budget does not change.
# The same resources and credentials as `usgs`: they write the same lake.
OPEN_METEO_TAGS = {**RUN_TAGS, "lagom/pipeline": "open_meteo", PROJECT_TAG: "endurance"}

# The dbt models each Open-Meteo job builds, selected by what they read (dbt's `+model`
# adds a model's ancestors), so the `usgs` job, which selects what is downstream of its
# own source, never builds them, nor they it. Silver is a view and costs nothing to
# rebuild; the gold tables are not, so a job builds only the gold it changes:
#   live     the cities and the newest forecasts: dim_endurance_city, fct_forecast_hourly; the
#            rule set, dim_endurance_rule; and the models over the verdicts the run stores
#            (fct_endurance_verdict_hourly, fct_endurance_window), see below
#   history  the past days: fct_conditions_hourly (millions of rows, incremental: a run
#            rebuilds only the hours its loads changed), and the ERA5 view
# Both build the city dimension, which each gold fact joins, so that a job never reads a
# dimension it has not made, and its tests find what they read among what it builds.
#
# One `@dbt_assets`, three steps. The models over the verdicts read the tables the asset
# `endurance/verdicts` writes (the dbt source says so in its `meta.dagster`), and that asset
# reads the models built before it, so the dbt models are both its parents and its children. A
# Dagster multi-asset that can be subsetted is cut into a step for each part of the graph a run
# selects: here the models and seeds the verdicts do not need, then the ones they read, and
# after the verdicts' step the two models over them (tests/test_definitions.py runs the live
# selection and pins that order). No second `@dbt_assets` is needed. Each step is its own
# `dbt build` of the models it holds with their tests. The last one also runs
# `reconcile_verdicts_vs_forecast`, a singular test over a model of each step, which fails the
# run if the verdicts are not those of the forecast gold serves (seen in a real run of the live
# selection over the CI fixture, 2026-12-05).
OPEN_METEO_LIVE_MODELS = build_dbt_asset_selection(
    [warehouse],
    dbt_select=(
        "+fct_forecast_hourly +dim_endurance_city +dim_endurance_rule +fct_endurance_window"
    ),
)
OPEN_METEO_HISTORY_MODELS = build_dbt_asset_selection(
    [warehouse], dbt_select="+fct_conditions_hourly +dim_endurance_city stg_open_meteo__era5"
)


# The verdicts of the issue the live run has just built (ADR-0058, decision 9): the endurance rule
# engine applied to each city's newest forecast, stored in the lake. It reads gold's forecast and
# cities and silver's air quality (the hours before the issue that the AQI's windows need), so
# Dagster runs it after the dbt step that builds them. Only the live job selects it.
@asset(
    key_prefix="endurance",
    group_name="endurance",
    tags={STAGE_TAG: "verdict"},
    deps=[
        AssetKey(["gold", "fct_forecast_hourly"]),
        AssetKey(["gold", "dim_endurance_city"]),
        AssetKey(["silver", "stg_open_meteo__air_quality"]),
    ],
)
def verdicts(context: AssetExecutionContext) -> None:
    """Judge each city's newest issue for models A and B and store the verdicts in the lake."""
    store_issue_verdicts(context)


# Every two hours: the newest forecasts, then the models, then the verdicts of the issue they
# hold (`endurance/verdicts`, above). The history job runs on its own.
open_meteo_live_job = define_asset_job(
    "open_meteo_live",
    selection=AssetSelection.assets(open_meteo_live_bronze, verdicts) | OPEN_METEO_LIVE_MODELS,
    tags=OPEN_METEO_TAGS,
)
# A history run's stop, in place of the 25 minutes every other run gets from the instance's
# `activeDeadlineSeconds` (infra/dagster-prod/values.yaml). Prod's first run with a full
# budget (2026-12-01) was stopped at 25 minutes with half of it loaded: Previous Runs answered
# in about 5.6 s a request, against about 1 s in the retired staging, and the run never
# reached dbt. An hour holds a full budget at that pace, and the models after it; the stop
# still ends a hung run before the next day's.
HISTORY_DEADLINE_SECONDS = 3600
# A history run's memory. Its load leaves the run's process at about 710 MiB resident, and dbt
# then builds `fct_conditions_hourly` from every key the backfill loaded since the last build.
# Prod's runs of 2026-12-14 and 12-15 failed there with DuckDB out of memory at 256MB, after
# loading 600,000 rows or more. The request stays the one every run declares, so the budget
# check is unchanged; the limit above it is a burst the node must have room for (it had about
# 3 GiB free on 2026-12-15, `kubectl top node`). DuckDB gets 512MB. At 1.5 GiB the container
# peaked at 1,403 MiB on 2026-12-16, a run that loaded two failed days at once (dbt's process
# 937 MiB), and at 1,191 MiB on 12-17: DuckDB's limit does not bound dbt's whole process. The
# limit is 2 GiB, so a catch-up after more failed days still has room; the node had about
# 3.4 GiB free on 2026-12-17.
HISTORY_RUN_RESOURCES = {
    "requests": RUN_RESOURCES["requests"],
    "limits": {"memory": "2Gi"},
}
HISTORY_DUCKDB_MEMORY_LIMIT = "512MB"
# Once a day: the past days, within the daily budget of weighted calls, and the models only
# when it loaded something (the asset yields nothing otherwise, and Dagster skips the step).
open_meteo_history_job = define_asset_job(
    "open_meteo_history",
    selection=AssetSelection.assets(open_meteo_history_bronze) | OPEN_METEO_HISTORY_MODELS,
    tags={
        **OPEN_METEO_TAGS,
        # camelCase, as the instance writes it: the launcher merges the two key by key.
        "dagster-k8s/config": {
            "container_config": {
                "resources": HISTORY_RUN_RESOURCES,
                "env": [
                    *WRITER_ENV,
                    {"name": "LAGOM_DUCKDB_MEMORY_LIMIT", "value": HISTORY_DUCKDB_MEMORY_LIMIT},
                ],
            },
            "job_spec_config": {"activeDeadlineSeconds": HISTORY_DEADLINE_SECONDS},
        },
    },
)

# The endurance study (ADR-0065): the last year's hours judged and counted, then the models over
# the counts. The asset reads the whole year each time, so it follows the history but does not
# wait for it: a day with nothing new to load gives the same tables again.
ENDURANCE_STUDY_MODELS = build_dbt_asset_selection(
    [warehouse], dbt_select="fct_endurance_study_profile fct_endurance_study_reduction"
)


@multi_asset(
    name="study",
    specs=[
        AssetSpec(
            key,
            group_name="endurance",
            tags={STAGE_TAG: "verdict"},
            deps=[
                AssetKey(["gold", "fct_conditions_hourly"]),
                AssetKey(["gold", "dim_endurance_city"]),
            ],
        )
        for key in STUDY_ASSETS
    ],
)
def study(context: AssetExecutionContext) -> Iterator[MaterializeResult[None]]:
    """Judge the last year of every city, and how much of the advice PCA keeps."""
    yield from store_study(context)


# The history's stop, an hour: at production size it took 90 seconds on a Mac (2026-12-24), and
# the node is several times slower.
endurance_study_job = define_asset_job(
    "endurance_study",
    selection=AssetSelection.assets(study) | ENDURANCE_STUDY_MODELS,
    tags={
        **OPEN_METEO_TAGS,
        "dagster-k8s/config": {
            "container_config": {"resources": RUN_RESOURCES, "env": WRITER_ENV},
            "job_spec_config": {"activeDeadlineSeconds": HISTORY_DEADLINE_SECONDS},
        },
    },
)

# What the dashboards' render holds (ADR-0044, decisions 7 to 9): read-only
# credentials for the lake, and a write token for the dashboards bucket alone.
# No owner's password, no write token for the lake, nothing from
# `postgres-app` or `r2-lake`: tests/test_definitions.py reads the Pod's
# environment and fails if one appears. Same variable names as the writers',
# so `attach_lake` and the dbt `lake` target read them unchanged, and the password
# is in PGPASSWORD, as the writers'. The dashboards bucket's name is not secret, so
# it is LAGOM_DASHBOARDS_BUCKET in the environment's values.
READER_ENV = [
    _secret_env("PGPASSWORD", "lake-reader-credentials", "password"),
    {
        "name": "LAGOM_LAKE_CATALOG",
        "value": (
            "ducklake:postgres:host=postgres-rw port=5432 dbname=lagom "
            "user=lake_reader sslmode=require"
        ),
    },
    _secret_env("LAGOM_R2_ACCESS_KEY_ID", "r2-lake-reader", "ACCESS_KEY_ID"),
    _secret_env("LAGOM_R2_SECRET_ACCESS_KEY", "r2-lake-reader", "ACCESS_SECRET_KEY"),
    _secret_env("LAGOM_R2_ENDPOINT", "r2-lake-reader", "ENDPOINT"),
]
DASHBOARDS_ENV = [
    *READER_ENV,
    _secret_env("LAGOM_DASHBOARDS_ACCESS_KEY_ID", "r2-dashboards", "ACCESS_KEY_ID"),
    _secret_env("LAGOM_DASHBOARDS_SECRET_ACCESS_KEY", "r2-dashboards", "ACCESS_SECRET_KEY"),
    _secret_env("LAGOM_DASHBOARDS_ENDPOINT", "r2-dashboards", "ENDPOINT"),
]
# The same tag as the pipeline's jobs: the run queue then never runs the
# render beside `usgs`, so the node's budget (one run's memory) is unchanged.
DASHBOARDS_TAGS = {
    **PIPELINE_TAG,
    PROJECT_TAG: "usgs",
    "dagster-k8s/config": {"container_config": {"resources": RUN_RESOURCES, "env": DASHBOARDS_ENV}},
}


# No `deps` on gold: an asset downstream of `usgs/events` would be selected by
# the `usgs` job (`.downstream()` above) and run with the writers' credentials.
# The key is `dashboards/pages` because an asset and a job cannot share a name
# in one repository, and the job is `dashboards`.
@asset(key_prefix="dashboards", group_name="dashboards", tags={STAGE_TAG: "publish"})
def pages(context: AssetExecutionContext) -> None:
    """The boards, rendered against the lake, checked, and published to the bucket."""
    published = run_reports(REPO)
    context.log.info(f"published {len(published)} page(s): {', '.join(published)}")
    log_memory_peak(context)


# After `pages`, so a failure here leaves the reports current: they upload first.
# The same tags and credentials as the reports (ADR-0056).
@asset(key_prefix="dashboards", group_name="dashboards", deps=[pages], tags={STAGE_TAG: "publish"})
def docs(context: AssetExecutionContext) -> None:
    """dbt's documentation, generated against the lake, checked, and published as one page."""
    context.log.info(f"published {run_docs(REPO)}")
    log_memory_peak(context)


# Last, after the documentation it links to (ADR-0063): the index of every
# project, report, table and tool. JOBS and SCHEDULES, defined below, are read when it runs.
@asset(key_prefix="dashboards", group_name="dashboards", deps=[docs], tags={STAGE_TAG: "publish"})
def portal(context: AssetExecutionContext) -> None:
    """The portal: its boards drawn and checked, the platform's state read, all published."""
    specs = warehouse.specs
    status = Status(
        jobs=job_health(context.instance, [job.name for job in JOBS]),
        tables=table_states(
            context.instance, [spec.key.path[-1] for spec in specs if spec.key.path[0] == "gold"]
        ),
        checks=check_counts(context.instance, warehouse.check_keys),
    )
    schedules = {
        schedule.job_name: cron_words(str(schedule.cron_schedule)) for schedule in SCHEDULES
    }
    objects = build_portal(
        REPO,
        {job.name: (job.tags or {})[PROJECT_TAG] for job in JOBS},
        {job.name: schedules.get(job.name, "after new earthquakes arrive") for job in JOBS},
        status,
        draw_boards(REPO),
        datetime.now(UTC),
    )
    published = run_portal(objects)
    context.log.info(f"published {len(published)} portal object(s)")
    log_memory_peak(context)


dashboards_job = define_asset_job(
    "dashboards", selection=AssetSelection.groups("dashboards"), tags=DASHBOARDS_TAGS
)


@op(tags={STAGE_TAG: "maintenance"})
def compact_lake(context: OpExecutionContext) -> None:
    # The retention is the environment's: a missing LAGOM_ENVIRONMENT fails here, before
    # the lake is touched.
    retention_days = open_meteo_policy().forecast_retention_days
    connection = attach_lake()
    try:
        deleted = retain_and_compact(
            connection, retention_days, datetime.now(UTC), log=context.log.info
        )
    finally:
        connection.close()
    if deleted.forecasts is None:
        context.log.info("no Open-Meteo forecast table yet: nothing to delete")
    else:
        context.log.info(
            f"deleted {deleted.forecasts} Open-Meteo forecast rows issued more than "
            f"{retention_days} days ago"
        )
    if deleted.verdicts is None:
        context.log.info("no endurance verdict table yet: nothing to delete")
    else:
        context.log.info(
            f"deleted {deleted.verdicts} endurance verdict rows issued more than "
            f"{retention_days} days ago (the kept verdicts stay)"
        )
    context.log.info("DuckLake merged, expired and cleaned")
    log_memory_peak(context)


@op(tags={STAGE_TAG: "maintenance"})
def grant_lake_reader(context: OpExecutionContext) -> None:
    """The read-only role can read every table DuckLake has made so far."""
    grant_reader_access()
    context.log.info("catalog read access granted to the read-only role")


# The two ops do not depend on each other: a role that is missing fails the
# grant, not the compaction.
@job(tags={**RUN_TAGS, PROJECT_TAG: "platform"})
def lake_maintenance() -> None:
    compact_lake()
    grant_lake_reader()


@job(
    tags={
        PROJECT_TAG: "platform",
        "dagster-k8s/config": {"container_config": {"resources": RUN_RESOURCES, "env": READER_ENV}},
    },
    executor_def=in_process_executor,
)
def source_freshness() -> None:
    check_source_freshness()


# Every job: the daily summary names each one, so a job that stops running shows.
JOBS: list[JobLike] = [
    usgs_job,
    open_meteo_live_job,
    open_meteo_history_job,
    endurance_study_job,
    lake_maintenance,
    dashboards_job,
    source_freshness,
]

SCHEDULES = [
    # Twice a day: the dashboards show the last 30 days, which two loads a
    # day keep current enough, and it leaves the single run slot free
    # for other jobs. The Healthchecks.io check carries the same cron
    # (docs/runbook.md, Pipeline heartbeat).
    ScheduleDefinition(
        job=usgs_job,
        cron_schedule="0 6,18 * * *",
        execution_timezone="UTC",
        default_status=DefaultScheduleStatus.RUNNING,
    ),
    # Once a day, away from the usgs runs at 06:00 and 18:00.
    ScheduleDefinition(
        job=lake_maintenance,
        cron_schedule="15 4 * * *",
        execution_timezone="UTC",
        default_status=DefaultScheduleStatus.RUNNING,
    ),
    # Every two hours, 20 minutes past: clear of usgs at 06:00 and 18:00 and of the
    # maintenance at 04:15. The slot takes one run at a time, so a run that lasts past
    # the next start queues it. Two hours is the operator's choice of coverage over
    # refresh (ADR-0057, decision 3).
    ScheduleDefinition(
        job=open_meteo_live_job,
        cron_schedule="20 */2 * * *",
        execution_timezone="UTC",
        default_status=DefaultScheduleStatus.RUNNING,
    ),
    # Once a day, between the live runs of 02:20 and 04:20. A run is stopped after an hour
    # (HISTORY_DEADLINE_SECONDS); one that lasts past 04:15 or 04:20 queues the
    # maintenance and the live run behind it, as the single run slot does.
    ScheduleDefinition(
        job=open_meteo_history_job,
        cron_schedule="40 3 * * *",
        execution_timezone="UTC",
        default_status=DefaultScheduleStatus.RUNNING,
    ),
    # Once a day, after the history run and before the 06:00 usgs run, whose dashboards show it.
    ScheduleDefinition(
        job=endurance_study_job,
        cron_schedule="5 5 * * *",
        execution_timezone="UTC",
        default_status=DefaultScheduleStatus.RUNNING,
    ),
    ScheduleDefinition(
        job=source_freshness,
        cron_schedule="50 * * * *",
        execution_timezone="UTC",
        default_status=DefaultScheduleStatus.RUNNING,
    ),
]

defs = Definitions(
    assets=[
        usgs_events,
        open_meteo_live_bronze,
        open_meteo_history_bronze,
        warehouse,
        verdicts,
        study,
        pages,
        docs,
        portal,
    ],
    # Every step in the run's own process. The default executor starts each
    # step in a new Python process beside the run's, which holds Dagster, dlt
    # and dbt's imports a second time. The steps run one after the other
    # anyway, so nothing is lost. dbt still runs as its own process.
    executor=in_process_executor,
    jobs=JOBS,
    schedules=SCHEDULES,
    # Reads TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID now: without them the code
    # location does not load (ADR-0062). They stay in the code server's
    # environment, which every run inherits: run Pods import this module too.
    sensors=[
        *build_alarm_sensors(JOBS),
        build_render_trigger(usgs_job, dashboards_job),
        build_stage_metrics_sensor(),
    ],
    resources={
        "dbt": DbtCliResource(project_dir=warehouse_project),
        "freshness_dbt": DbtCliResource(
            project_dir=WAREHOUSE, profiles_dir=WAREHOUSE, target="lake_read_only"
        ),
    },
)
