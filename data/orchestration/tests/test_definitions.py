"""The code location loads, and its graph is the one the ADR describes."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from dagster import (
    AssetKey,
    AssetsDefinition,
    DagsterRun,
    DefaultScheduleStatus,
    DefaultSensorStatus,
    JobDefinition,
)

WAREHOUSE = Path(__file__).resolve().parents[2] / "warehouse"
# The jobs that write the lake, with the credentials of `WRITER_ENV`.
PIPELINE_JOBS = {
    "usgs",
    "open_meteo_live",
    "open_meteo_history",
    "endurance_study",
    "lake_maintenance",
}
# `dbt parse` reads the profile but opens no connection: placeholders suffice.
PARSE_ENV = {
    "LAGOM_LAKE_CATALOG": "ducklake:parse.ducklake",
    "LAGOM_LAKE_DATA_PATH": "parse/",
    "LAGOM_LAKE_METADATA_SCHEMA": "main",
    "LAGOM_R2_ACCESS_KEY_ID": "parse",
    "LAGOM_R2_SECRET_ACCESS_KEY": "parse",
    "LAGOM_R2_ENDPOINT": "https://parse.invalid",
}


@pytest.fixture(scope="module")
def defs(tmp_path_factory: pytest.TempPathFactory):  # type: ignore[no-untyped-def]
    logs = tmp_path_factory.mktemp("dbt-logs")
    subprocess.run(
        [
            "dbt",
            "parse",
            "--project-dir",
            str(WAREHOUSE),
            "--profiles-dir",
            str(WAREHOUSE),
            "--target",
            "lake",
            "--log-path",
            str(logs),
            "--quiet",
        ],
        check=True,
        env={**os.environ, **PARSE_ENV},
    )
    # The code location refuses to load without the alarm's Telegram credentials (ADR-0062);
    # the sensors capture them when the module is imported.
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TELEGRAM_BOT_TOKEN", "1:test")
        patch.setenv("TELEGRAM_CHAT_ID", "0")
        from lagom_orchestration.definitions import defs

    return defs


def test_silver_reads_the_dlt_asset(defs) -> None:  # type: ignore[no-untyped-def]
    graph = defs.resolve_asset_graph()
    silver = AssetKey(["silver", "stg_usgs__events"])
    assert AssetKey(["usgs", "events"]) in graph.get(silver).parent_keys


def test_every_asset_and_job_of_the_module_is_registered(defs) -> None:  # type: ignore[no-untyped-def]
    """Dagster says nothing about an asset that `Definitions` leaves out: the portal was, and
    its job succeeded without building it (#230). A job left out of `JOBS` still runs by its
    schedule, but the failure alarm does not watch it."""
    from lagom_orchestration import definitions

    members = vars(definitions).values()
    assets = {key for a in members if isinstance(a, AssetsDefinition) for key in a.keys}
    # `define_asset_job` returns a type of its own, which dagster does not export.
    job_types = (JobDefinition, type(definitions.usgs_job))
    jobs = {j.name for j in members if isinstance(j, job_types)}

    assert assets and assets <= defs.resolve_asset_graph().get_all_asset_keys()
    assert jobs == {j.name for j in definitions.JOBS}


def test_jobs_and_schedules(defs) -> None:  # type: ignore[no-untyped-def]
    assert {j.name for j in defs.resolve_all_job_defs()} >= {
        "usgs",
        "open_meteo_live",
        "open_meteo_history",
        "endurance_study",
        "lake_maintenance",
        "dashboards",
        "source_freshness",
    }
    crons = {s.job_name: s.cron_schedule for s in defs.schedules}  # type: ignore[union-attr]
    assert crons == {
        "usgs": "0 6,18 * * *",
        "lake_maintenance": "15 4 * * *",
        "open_meteo_live": "20 */2 * * *",
        "open_meteo_history": "40 3 * * *",
        "endurance_study": "5 5 * * *",
        "source_freshness": "50 * * * *",
    }
    # Every schedule is on from the start: a schedule that is off runs nothing.
    assert all(s.default_status == DefaultScheduleStatus.RUNNING for s in defs.schedules)  # type: ignore[union-attr]


def test_jobs_and_assets_declare_the_observability_contract(defs) -> None:  # type: ignore[no-untyped-def]
    from lagom_orchestration.observability import ASSET_STAGES, PROJECT_TAG, STAGE_TAG

    for job in defs.jobs:
        assert job.tags.get(PROJECT_TAG), job.name
    for asset in defs.assets:
        for spec in asset.specs:
            assert spec.tags.get(STAGE_TAG) in ASSET_STAGES, spec.key.to_user_string()


def test_dbt_tests_are_exposed_as_asset_checks(defs) -> None:  # type: ignore[no-untyped-def]
    from dagster import AssetCheckKey

    graph = defs.resolve_asset_graph()
    key = AssetKey(["gold", "fct_earthquakes"])
    assert AssetCheckKey(key, "unique_fct_earthquakes_event_id") in graph.asset_check_keys
    assert AssetCheckKey(key, "reconcile_fct_vs_silver") in graph.asset_check_keys


def test_the_alarm_sensors_are_registered_and_running(defs) -> None:  # type: ignore[no-untyped-def]
    assert {s.name for s in defs.sensors} == {
        "daily_run_summary",
        "run_failure_alarm",
        "render_dashboards_after_usgs",
        "stage_metrics",
    }
    assert all(s.default_status == DefaultSensorStatus.RUNNING for s in defs.sensors)


def test_every_step_of_every_job_has_the_stage_its_metrics_carry(defs) -> None:  # type: ignore[no-untyped-def]
    """A step with no stage, or assets of two, would be missing from the panel's stages."""
    from lagom_orchestration.stage_metrics import _step_stage

    for job in defs.resolve_all_job_defs():
        for node in job.graph.nodes:
            assert _step_stage(job, node.name), (job.name, node.name)


def test_the_code_location_does_not_load_without_the_bot_token(defs) -> None:  # type: ignore[no-untyped-def]
    """The real load path: a code server started without the variable stops.

    `defs` is requested so the dbt manifest the module reads already exists.
    """
    env = {k: v for k, v in os.environ.items() if k != "TELEGRAM_BOT_TOKEN"}
    env["PYTHONPATH"] = os.pathsep.join(sys.path)
    done = subprocess.run(
        [sys.executable, "-c", "import lagom_orchestration.definitions"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert done.returncode != 0
    assert "TELEGRAM_BOT_TOKEN is not set or is empty" in done.stderr


def test_the_code_location_loads_with_only_the_telegram_credentials(defs, tmp_path) -> None:  # type: ignore[no-untyped-def]
    """What the code server and an untagged run hold is enough to import the module.

    The credentials are not in the code server's environment (ADR-0044), so the
    module must not read one when it loads. The process gets the Telegram
    credentials and nothing else of the platform's: no catalog, no R2 key,
    no dlt variable.
    """
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "PYTHONPATH": os.pathsep.join(sys.path),
        "TELEGRAM_BOT_TOKEN": "1:test",
        "TELEGRAM_CHAT_ID": "0",
    }
    done = subprocess.run(
        [sys.executable, "-c", "import lagom_orchestration.definitions"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr


def test_steps_run_in_the_runs_process(defs) -> None:  # type: ignore[no-untyped-def]
    for job in defs.resolve_all_job_defs():
        if job.name in PIPELINE_JOBS | {"dashboards", "source_freshness"}:
            assert job.executor_def.name == "in_process", job.name


def test_run_resources_override_the_code_servers(defs) -> None:  # type: ignore[no-untyped-def]
    """A run's tag wins over the code location's resources, key by key.

    The code location passes its own resources to every run; this is the
    merge dagster-k8s applies on top of them when it builds the run's Pod.
    """
    from dagster_k8s.container_context import K8sContainerContext
    from dagster_k8s.job import get_user_defined_k8s_config

    from lagom_orchestration.definitions import HISTORY_RUN_RESOURCES, RUN_RESOURCES

    code_location = K8sContainerContext(
        resources={"requests": {"cpu": "50m", "memory": "320Mi"}, "limits": {"memory": "512Mi"}}
    )
    for job in defs.resolve_all_job_defs():
        if job.name not in PIPELINE_JOBS | {"dashboards", "source_freshness"}:
            continue
        # Freshness just reads; the other jobs keep their existing queue tags.
        if job.name == "source_freshness":
            assert "lagom/pipeline" not in job.tags
        else:
            expected = "open_meteo" if job.name.startswith(("open_meteo", "endurance")) else "usgs"
            assert job.tags["lagom/pipeline"] == expected, job.name
        run = code_location.merge(
            K8sContainerContext(run_k8s_config=get_user_defined_k8s_config(job.tags))
        )
        expected_resources = (
            HISTORY_RUN_RESOURCES if job.name == "open_meteo_history" else RUN_RESOURCES
        )
        assert run.run_k8s_config.container_config["resources"] == expected_resources, job.name


def _run_pod_env(job, code_location_env):  # type: ignore[no-untyped-def]
    """The environment of the container a run of `job` gets, as the daemon builds it.

    The code location's environment travels as the run's container context
    (the chart's `includeConfigInLaunchedRuns`); the job's tags are merged over
    it by the launcher's own `get_container_context_for_run`, and the Job
    comes out of `construct_dagster_k8s_job`, the function the launcher calls.
    Only the launcher's start-up is replaced: it would open a kubeconfig.
    """
    from unittest.mock import MagicMock

    from dagster._core.code_pointer import ModuleCodePointer
    from dagster._core.origin import JobPythonOrigin, RepositoryPythonOrigin
    from dagster_k8s import K8sRunLauncher
    from dagster_k8s.job import construct_dagster_k8s_job

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("dagster_k8s.launcher.load_kubernetes_config", MagicMock())
        launcher = K8sRunLauncher(
            dagster_home="/opt/dagster/dagster_home",
            instance_config_map="dagster-instance",
            postgres_password_secret="dagster-db",
            service_account_name="dagster",
            job_image="example.invalid/lagom-orchestration:test",
            job_namespace="prod",
            k8s_client_batch_api=MagicMock(),
            k8s_client_core_api=MagicMock(),
        )
    repository = RepositoryPythonOrigin(
        executable_path="python",
        code_pointer=ModuleCodePointer("lagom_orchestration.definitions", "defs"),
        container_image="example.invalid/lagom-orchestration:test",
        container_context={"k8s": {"env": code_location_env, "namespace": "prod"}},
    )
    run = DagsterRun(
        job_name=job.name,
        tags=job.tags,
        job_code_origin=JobPythonOrigin(job.name, repository),
    )
    context = launcher.get_container_context_for_run(run)
    kubernetes_job = construct_dagster_k8s_job(
        job_config=context.get_k8s_job_config(repository.container_image, launcher),
        args=["dagster", "api", "execute_run"],
        job_name="dagster-run-test",
        user_defined_k8s_config=context.run_k8s_config,
    )
    return list(kubernetes_job.spec.template.spec.containers[0].env)


# What the code server holds: what it needs to load, which a run's process needs too.
LOADING_ENV = [
    {
        "name": "TELEGRAM_BOT_TOKEN",
        "valueFrom": {"secretKeyRef": {"name": "dagster-telegram", "key": "bot-token"}},
    },
    {
        "name": "TELEGRAM_CHAT_ID",
        "valueFrom": {"secretKeyRef": {"name": "dagster-telegram", "key": "chat-id"}},
    },
]
WRITER_SECRETS = {
    "PGPASSWORD": ("postgres-app", "password"),
    "LAGOM_R2_ACCESS_KEY_ID": ("r2-lake", "ACCESS_KEY_ID"),
    "LAGOM_R2_SECRET_ACCESS_KEY": ("r2-lake", "ACCESS_SECRET_KEY"),
    "LAGOM_R2_ENDPOINT": ("r2-lake", "ENDPOINT"),
}


def test_the_writing_jobs_pods_get_the_owner_and_write_credentials(defs) -> None:  # type: ignore[no-untyped-def]
    """The tag adds to the code server's environment; it does not replace it."""
    for job in defs.resolve_all_job_defs():
        if job.name not in PIPELINE_JOBS:
            continue
        env = {e.name: e for e in _run_pod_env(job, LOADING_ENV)}
        for name, (secret, key) in WRITER_SECRETS.items():
            ref = env[name].value_from.secret_key_ref
            assert (ref.name, ref.key) == (secret, key), (job.name, name)
        # The code server's own variable is still there, and the composed
        # variables follow the Secrets they read: Kubernetes expands $(NAME)
        # only from variables defined above it.
        assert env["TELEGRAM_BOT_TOKEN"].value_from.secret_key_ref.name == "dagster-telegram"
        names = list(env)
        for name, value in {k: v.value for k, v in env.items() if v.value}.items():
            for reference in re.findall(r"\$\((\w+)\)", value):
                assert names.index(reference) < names.index(name), (job.name, name)


def test_no_jobs_connection_string_holds_a_password(defs) -> None:  # type: ignore[no-untyped-def]
    """DuckDB and psycopg repeat the string they could not connect to (#143)."""
    from sqlalchemy.engine import make_url

    for job in defs.resolve_all_job_defs():
        env = {e.name: e for e in _run_pod_env(job, LOADING_ENV)}
        # A Secret's `uri` key is a string with the password already inside.
        keys = {e.value_from.secret_key_ref.key for e in env.values() if e.value_from}
        assert not {key for key in keys if "uri" in key.lower()}, job.name
        # Only the variables libpq and the R2 clients read come from a Secret, so a string
        # that composes one from another variable shows it by name.
        for name in ("PG_URI", "DESTINATION__DUCKLAKE__CREDENTIALS__CATALOG", "LAGOM_LAKE_CATALOG"):
            if name in env:
                assert env[name].value_from is None, (job.name, name)
                assert "PASSWORD" not in env[name].value.upper(), (job.name, name)
        if "PG_URI" in env:
            uri = make_url(env["PG_URI"].value)
            assert (uri.username, uri.password, uri.host) == ("lagom", None, "postgres-rw")


def test_a_code_server_that_still_holds_the_credentials_adds_no_duplicates(defs) -> None:  # type: ignore[no-untyped-def]
    """The rollout's first step (runbook): the image has the tags, the values still the variables.

    The two lists name the same variables with the same values; the merge must
    keep one of each, or the Pod's environment would define a name twice.
    """
    from lagom_orchestration.definitions import WRITER_ENV

    for job in defs.resolve_all_job_defs():
        if job.name not in PIPELINE_JOBS:
            continue
        names = [e.name for e in _run_pod_env(job, [*WRITER_ENV, *LOADING_ENV])]
        assert len(names) == len(set(names)), job.name


def test_a_pod_built_from_the_code_servers_environment_alone_has_no_credentials(defs) -> None:  # type: ignore[no-untyped-def]
    """An implicit asset job has no tags: its Pod holds only the code server's variables."""
    from dagster import define_asset_job

    untagged = define_asset_job("untagged", selection="*").resolve(
        asset_graph=defs.resolve_asset_graph()
    )
    env = {e.name: e for e in _run_pod_env(untagged, LOADING_ENV)}
    assert not set(WRITER_SECRETS) & set(env)
    assert not any(name.startswith("DESTINATION__") for name in env)
    assert "LAGOM_LAKE_CATALOG" not in env


INFRA = Path(__file__).resolve().parents[3] / "infra"
# Every variable a pipeline Pod had before the credentials moved to the jobs.
PIPELINE_ENV_NAMES = {
    "PG_URI",
    "PGPASSWORD",
    "PGSSLMODE",
    "LAGOM_R2_ACCESS_KEY_ID",
    "LAGOM_R2_SECRET_ACCESS_KEY",
    "LAGOM_R2_ENDPOINT",
    "DESTINATION__DUCKLAKE__CREDENTIALS__CATALOG",
    "DESTINATION__DUCKLAKE__CREDENTIALS__DUCKLAKE_NAME",
    "DESTINATION__DUCKLAKE__CREDENTIALS__METADATA_SCHEMA",
    "DESTINATION__DUCKLAKE__CREDENTIALS__STORAGE__BUCKET_URL",
    "DESTINATION__DUCKLAKE__CREDENTIALS__STORAGE__CREDENTIALS__AWS_ACCESS_KEY_ID",
    "DESTINATION__DUCKLAKE__CREDENTIALS__STORAGE__CREDENTIALS__AWS_SECRET_ACCESS_KEY",
    "DESTINATION__DUCKLAKE__CREDENTIALS__STORAGE__CREDENTIALS__ENDPOINT_URL",
    "DESTINATION__DUCKLAKE__CREDENTIALS__STORAGE__CREDENTIALS__REGION_NAME",
    "LAGOM_LAKE_CATALOG",
    "LAGOM_LAKE_DATA_PATH",
    "LAGOM_LAKE_METADATA_SCHEMA",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
}


def _code_server_env(environment: str):  # type: ignore[no-untyped-def]
    import yaml

    values = yaml.safe_load((INFRA / f"dagster-{environment}" / "values.yaml").read_text())
    deployment = values["dagster-user-deployments"]["deployments"][0]
    assert deployment["includeConfigInLaunchedRuns"]["enabled"] is True
    return deployment["env"]


@pytest.mark.parametrize("environment", ["prod"])
def test_the_code_server_holds_no_credential_but_the_ping_url(defs, environment) -> None:  # type: ignore[no-untyped-def]
    """Prod's real values, merged with the real tags (ADR-0044)."""
    code_server = _code_server_env(environment)
    secrets = {
        e["name"]: e["valueFrom"]["secretKeyRef"]["name"] for e in code_server if "valueFrom" in e
    }
    assert secrets == {
        "TELEGRAM_BOT_TOKEN": "dagster-telegram",
        "TELEGRAM_CHAT_ID": "dagster-telegram",
    }
    assert not any("$(" in e.get("value", "") for e in code_server)
    # What the sensor `stage_metrics` reads, both set here: without one its ticks fail.
    plain = {e["name"]: e.get("value") for e in code_server}
    assert plain["VICTORIAMETRICS_URL"] == "http://victoria-metrics.observability.svc:8428"
    assert plain["LAGOM_ENVIRONMENT"] == environment

    # A Pod from the code server's environment alone: no owner, no R2 token.
    only_the_code_server = [e["name"] for e in code_server]
    assert not {"PGPASSWORD", "PG_URI", "LAGOM_LAKE_CATALOG"} & set(only_the_code_server)
    assert not any("R2" in name or "AWS" in name for name in only_the_code_server)
    from dagster import define_asset_job

    untagged = define_asset_job("untagged", selection="*").resolve(
        asset_graph=defs.resolve_asset_graph()
    )
    alone = {e.name for e in _run_pod_env(untagged, code_server)}
    assert not alone & {
        "PGPASSWORD",
        "PG_URI",
        "LAGOM_R2_ACCESS_KEY_ID",
        "LAGOM_R2_SECRET_ACCESS_KEY",
    }
    assert not any(name.endswith(("CATALOG", "AWS_SECRET_ACCESS_KEY")) for name in alone)

    bucket = f"lagom-{environment}-lake"
    for job in defs.resolve_all_job_defs():
        if job.name not in PIPELINE_JOBS:
            continue
        pod = _run_pod_env(job, code_server)
        names = [e.name for e in pod]
        assert len(names) == len(set(names)), job.name
        assert PIPELINE_ENV_NAMES <= set(names), (job.name, PIPELINE_ENV_NAMES - set(names))
        values = {e.name: e.value for e in pod}
        assert values["DESTINATION__DUCKLAKE__CREDENTIALS__STORAGE__BUCKET_URL"] == f"s3://{bucket}"
        assert values["LAGOM_LAKE_DATA_PATH"] == f"s3://{bucket}/"
        # Every $(NAME) reads a variable defined above it, across both lists.
        for index, (name, value) in enumerate(values.items()):
            for reference in re.findall(r"\$\((\w+)\)", value or ""):
                assert reference in names[:index], (job.name, name, reference)


def test_budget_declares_the_runs_request(defs) -> None:  # type: ignore[no-untyped-def]
    """The budget check counts a run by its Application's annotation.

    Prod's Application pins an image, and the request is in the
    image, so the annotation must match the request of the code it runs:
    this compares it with the code in this checkout.
    """
    import yaml

    from lagom_orchestration.definitions import RUN_RESOURCES

    apps = sorted((Path(__file__).resolve().parents[3] / "infra" / "apps").glob("dagster-*.yaml"))
    assert apps
    for app in apps:
        annotations = yaml.safe_load(app.read_text())["metadata"]["annotations"]
        declared = annotations["lagom.dev/ephemeral-memory-request"]
        assert declared == RUN_RESOURCES["requests"]["memory"], app.name


# What the dashboards job's Pod may hold (ADR-0044, decisions 7 to 9), beyond
# what every run Pod has (the ping URL, Dagster's own database password): the
# read-only role's password, a read-only R2 token on the lake, and a token
# scoped to the dashboards bucket.
READER_SECRETS = {
    "PGPASSWORD": ("lake-reader-credentials", "password"),
    "LAGOM_R2_ACCESS_KEY_ID": ("r2-lake-reader", "ACCESS_KEY_ID"),
    "LAGOM_R2_SECRET_ACCESS_KEY": ("r2-lake-reader", "ACCESS_SECRET_KEY"),
    "LAGOM_R2_ENDPOINT": ("r2-lake-reader", "ENDPOINT"),
    "LAGOM_DASHBOARDS_ACCESS_KEY_ID": ("r2-dashboards", "ACCESS_KEY_ID"),
    "LAGOM_DASHBOARDS_SECRET_ACCESS_KEY": ("r2-dashboards", "ACCESS_SECRET_KEY"),
    "LAGOM_DASHBOARDS_ENDPOINT": ("r2-dashboards", "ENDPOINT"),
}


@pytest.mark.parametrize("environment", ["prod"])
def test_the_dashboards_pod_holds_the_readers_credentials_and_no_writers(  # type: ignore[no-untyped-def]
    defs, environment
) -> None:
    """Prod's real values, merged with the dashboards job's real tag."""
    job = next(j for j in defs.resolve_all_job_defs() if j.name == "dashboards")
    pod = _run_pod_env(job, _code_server_env(environment))
    names = [e.name for e in pod]
    assert len(names) == len(set(names))
    env = {e.name: e for e in pod}

    # Every Secret the Pod reads is one of these four: nothing from the
    # catalog owner (postgres-app) or the lake's write token (r2-lake).
    secrets = {
        e.name: (e.value_from.secret_key_ref.name, e.value_from.secret_key_ref.key)
        for e in pod
        if e.value_from
    }
    # DAGSTER_PG_PASSWORD is the run launcher's own, in every run Pod: the
    # run's process writes its events to Dagster's metadata database.
    assert secrets == {
        **READER_SECRETS,
        "TELEGRAM_BOT_TOKEN": ("dagster-telegram", "bot-token"),
        "TELEGRAM_CHAT_ID": ("dagster-telegram", "chat-id"),
        "DAGSTER_PG_PASSWORD": ("dagster-db", "postgresql-password"),
    }
    assert {name for name, _ in secrets.values()}.isdisjoint({"postgres-app", "r2-lake"})
    # No variable of the writers' set: not the owner's string, not dlt's
    # catalog or its storage keys.
    assert "PG_URI" not in env
    assert not [
        n
        for n in names
        if n.startswith("DESTINATION__")
        and n.endswith(("CATALOG", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "ENDPOINT_URL"))
    ]

    # The catalog string names the read-only role, the read-write Service of
    # the cluster, and carries no password: libpq reads PGPASSWORD.
    catalog = env["LAGOM_LAKE_CATALOG"].value
    assert "user=lake_reader" in catalog and "host=postgres-rw" in catalog
    assert "dbname=lagom" in catalog and "sslmode=require" in catalog
    assert "password" not in catalog.lower() and "$(" not in catalog
    assert not [e for e in pod if "$(" in (e.value or "")]

    # The bucket is the environment's own, and not the lake's.
    assert env["LAGOM_DASHBOARDS_BUCKET"].value == f"lagom-{environment}-dashboards"
    assert env["LAGOM_LAKE_DATA_PATH"].value == f"s3://lagom-{environment}-lake/"


def test_the_dashboards_job_is_queued_with_the_pipeline_and_in_its_own_group(defs) -> None:  # type: ignore[no-untyped-def]
    """Same tag as `usgs`: the run queue never runs the render beside it."""
    graph = defs.resolve_asset_graph()
    key = AssetKey(["dashboards", "pages"])
    docs = AssetKey(["dashboards", "docs"])
    assert graph.get(key).group_name == "dashboards"
    assert graph.get(docs).group_name == "dashboards"
    # Not downstream of the pipeline: `usgs` selects `.downstream()` and would
    # run the render with the writers' credentials.
    assert not graph.get(key).parent_keys
    usgs = next(j for j in defs.resolve_all_job_defs() if j.name == "usgs")
    assert not {key, docs} & usgs.asset_layer.executable_asset_keys
    job = next(j for j in defs.resolve_all_job_defs() if j.name == "dashboards")
    assert job.tags["lagom/pipeline"] == "usgs"
    # One job, one Pod, one set of credentials: the documentation is the second
    # step of the same run, after the reports, so a failure of it leaves them current;
    # the portal is the third, after the documentation it links to (ADR-0063).
    portal = AssetKey(["dashboards", "portal"])
    assert job.asset_layer.executable_asset_keys == {key, docs, portal}
    assert graph.get(docs).parent_keys == {key}
    assert graph.get(portal).parent_keys == {docs}
    assert portal not in usgs.asset_layer.executable_asset_keys


@pytest.mark.parametrize("environment", ["prod"])
def test_source_freshness_has_only_lake_reader_credentials(defs, environment) -> None:  # type: ignore[no-untyped-def]
    job = _job(defs, "source_freshness")
    pod = _run_pod_env(job, _code_server_env(environment))
    secrets = {
        e.name: (e.value_from.secret_key_ref.name, e.value_from.secret_key_ref.key)
        for e in pod
        if e.value_from
    }
    assert secrets == {
        **{
            name: value
            for name, value in READER_SECRETS.items()
            if not name.startswith("LAGOM_DASHBOARDS_")
        },
        "TELEGRAM_BOT_TOKEN": ("dagster-telegram", "bot-token"),
        "TELEGRAM_CHAT_ID": ("dagster-telegram", "chat-id"),
        "DAGSTER_PG_PASSWORD": ("dagster-db", "postgresql-password"),
    }
    catalog = next(e.value for e in pod if e.name == "LAGOM_LAKE_CATALOG")
    assert "user=lake_reader" in catalog and "password" not in catalog


def _job(defs, name):  # type: ignore[no-untyped-def]
    return next(j for j in defs.resolve_all_job_defs() if j.name == name)


def _models(job):  # type: ignore[no-untyped-def]
    """The dbt models a job builds, by the schema and name of their asset keys."""
    return {
        k.path[-1] for k in job.asset_layer.executable_asset_keys if k.path[0] in {"silver", "gold"}
    }


LIVE_MODELS = {
    "stg_open_meteo__cities",
    "stg_open_meteo__forecast",
    "stg_open_meteo__air_quality",
    "dim_endurance_city",
    "fct_forecast_hourly",
    "dim_endurance_rule",
    "fct_endurance_verdict_hourly",
    "fct_endurance_window",
}
# The models that read the verdicts the live run stores: built after the verdicts' step.
VERDICT_MODELS = {"fct_endurance_verdict_hourly", "fct_endurance_window"}
HISTORY_MODELS = {
    "stg_open_meteo__cities",
    "dim_endurance_city",
    "stg_open_meteo__previous_runs",
    "stg_open_meteo__air_quality",
    "stg_open_meteo__era5",
    "fct_conditions_hourly",
}


def test_each_open_meteo_job_loads_its_bronze_then_builds_the_models_it_changes(defs) -> None:  # type: ignore[no-untyped-def]
    """Gold costs memory to build: each job builds only the gold its load changes."""
    live = _job(defs, "open_meteo_live")
    history = _job(defs, "open_meteo_history")

    def bronze(job):  # type: ignore[no-untyped-def]
        return {
            k.path[-1] for k in job.asset_layer.executable_asset_keys if k.path[0] == "open_meteo"
        }

    assert bronze(live) == {"cities", "forecast", "air_quality"}
    assert bronze(history) == {"previous_runs", "era5"}
    assert _models(live) == LIVE_MODELS
    assert _models(history) == HISTORY_MODELS
    # The multi-million-row history table is not rebuilt every two hours.
    assert "fct_conditions_hourly" not in _models(live)
    # Nothing of the earthquakes, and nothing of the dashboards, in either.
    for job in (live, history):
        assert AssetKey(["usgs", "events"]) not in job.asset_layer.executable_asset_keys
        assert not any(k.path[0] == "dashboards" for k in job.asset_layer.executable_asset_keys)


VERDICTS = AssetKey(["endurance", "verdicts"])
GOLD = "gold"


def _step_of(job, key):  # type: ignore[no-untyped-def]
    """The name of the step (node) of `job` that produces the asset `key`."""
    from dagster._core.definitions.dependency import NodeHandle

    return next(
        node.name
        for node in job.graph.nodes
        if key in job.asset_layer.get_selected_entity_keys_for_node(NodeHandle(node.name, None))
    )


def _upstream_steps(job, step):  # type: ignore[no-untyped-def]
    """Every step that must finish before `step` starts, transitively."""
    structure = job.graph.dependency_structure
    found: set[str] = set()
    pending = [step]
    while pending:
        for deps in structure.input_to_upstream_outputs_for_node(pending.pop()).values():
            for dep in deps:
                if dep.node.name not in found:
                    found.add(dep.node.name)
                    pending.append(dep.node.name)
    return found


def test_the_verdicts_asset_reads_the_models_and_the_models_over_them_read_it(defs) -> None:  # type: ignore[no-untyped-def]
    """The dbt source maps both verdict tables to `endurance/verdicts`, so the graph says the
    models over them come after the asset that writes them."""
    graph = defs.resolve_asset_graph()
    assert graph.get(VERDICTS).parent_keys == {
        AssetKey(["gold", "fct_forecast_hourly"]),
        AssetKey(["gold", "dim_endurance_city"]),
        AssetKey(["silver", "stg_open_meteo__air_quality"]),
    }
    assert graph.get(AssetKey([GOLD, "fct_endurance_verdict_hourly"])).parent_keys == {VERDICTS}
    assert graph.get(AssetKey([GOLD, "fct_endurance_window"])).parent_keys == {
        AssetKey([GOLD, "fct_endurance_verdict_hourly"])
    }
    assert graph.get(AssetKey([GOLD, "dim_endurance_rule"])).parent_keys == {
        AssetKey(["seeds", "endurance_rules"])
    }


def test_the_live_job_builds_the_models_over_the_verdicts_after_the_verdicts_step(defs) -> None:  # type: ignore[no-untyped-def]
    """One `@dbt_assets` is both upstream and downstream of the verdicts: Dagster cuts it into
    steps, and the models over the verdicts are in a later step than the models the verdicts
    read. No other job runs the verdicts or the models over them."""
    live = _job(defs, "open_meteo_live")
    assert VERDICTS in live.asset_layer.executable_asset_keys
    verdicts = _step_of(live, VERDICTS)
    reads = {
        _step_of(live, AssetKey(key))
        for key in (
            ["gold", "fct_forecast_hourly"],
            ["gold", "dim_endurance_city"],
            ["silver", "stg_open_meteo__air_quality"],
        )
    }
    # The step before the verdicts' holds what they read, and is finished when they start.
    assert reads <= _upstream_steps(live, verdicts)
    for model in VERDICT_MODELS:
        step = _step_of(live, AssetKey([GOLD, model]))
        assert step not in reads | {verdicts}
        assert verdicts in _upstream_steps(live, step)
        assert reads <= _upstream_steps(live, step)
    # The rule dimension reads only a seed: it may be built with the first step.
    assert verdicts not in _upstream_steps(
        live, _step_of(live, AssetKey([GOLD, "dim_endurance_rule"]))
    )
    for name in ("usgs", "open_meteo_history", "dashboards"):
        job = _job(defs, name)
        assert VERDICTS not in job.asset_layer.executable_asset_keys
        assert not VERDICT_MODELS & _models(job)
        assert "dim_endurance_rule" not in _models(job)


def test_a_live_run_calls_dbt_before_and_after_the_verdicts(defs, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Run the live job's models and verdicts with dbt and the verdict step replaced by
    recorders: the order the calls come in is the order a run makes them, and the last dbt call
    holds exactly the models over the verdicts."""
    from dagster import AssetSelection, MaterializeResult, materialize
    from dagster_dbt import DbtCliResource

    from lagom_orchestration import definitions

    calls: list[tuple[str, frozenset[str]]] = []
    excluded_verdict_check: list[bool] = []

    class _Invocation:
        def __init__(self, keys):  # type: ignore[no-untyped-def]
            self.keys = keys

        def stream(self):  # type: ignore[no-untyped-def]
            # What dbt reports for each model it built: a step with nothing to report has
            # nothing downstream of it run.
            return iter([MaterializeResult(asset_key=key) for key in self.keys])

    class _Dbt(DbtCliResource):
        def cli(self, args, *, context=None, **kwargs):  # type: ignore[no-untyped-def]
            models = frozenset(
                key.path[-1]
                for key in context.selected_asset_keys
                if key.path[0] in {"silver", "gold"}
            )
            calls.append(("dbt", models))
            if models & {"fct_forecast_hourly", "fct_endurance_verdict_hourly"}:
                excluded_verdict_check.append("fqn:reconcile_verdicts_vs_forecast" in args)
            # In the order of the graph: a multi-asset must yield a model after its parents.
            deps = context.assets_def.asset_deps
            keys = context.selected_asset_keys
            ordered: list[AssetKey] = []
            while len(ordered) < len(keys):
                ordered += sorted(
                    (key for key in keys - set(ordered) if not (deps[key] & (keys - set(ordered)))),
                    key=str,
                )
            return _Invocation(ordered)

    monkeypatch.setattr(definitions, "log_memory_peak", lambda context: None)
    monkeypatch.setattr(
        definitions, "store_issue_verdicts", lambda context: calls.append(("verdicts", frozenset()))
    )
    result = materialize(
        [definitions.warehouse, definitions.verdicts],
        selection=AssetSelection.assets(definitions.verdicts) | definitions.OPEN_METEO_LIVE_MODELS,
        resources={"dbt": _Dbt(project_dir=str(WAREHOUSE))},
    )

    assert result.success
    names = [name for name, _ in calls]
    assert names.count("verdicts") == 1
    after = calls[names.index("verdicts") + 1 :]
    before = calls[: names.index("verdicts")]
    assert [models for _, models in after] == [frozenset(VERDICT_MODELS)]
    assert excluded_verdict_check == [True, False]
    built_before = frozenset().union(*(models for _, models in before))
    assert built_before == LIVE_MODELS - VERDICT_MODELS


def test_the_study_job_builds_its_two_models_and_nothing_else(defs) -> None:  # type: ignore[no-untyped-def]
    job = _job(defs, "endurance_study")
    assert _models(job) == {"fct_endurance_study_profile", "fct_endurance_study_reduction"}
    graph = defs.resolve_asset_graph()
    for table in ("study_profile", "study_reduction"):
        parents = graph.get(AssetKey(["gold", f"fct_endurance_{table}"])).parent_keys
        assert AssetKey(["endurance", table]) in parents


def test_the_usgs_job_never_builds_the_open_meteo_models(defs) -> None:  # type: ignore[no-untyped-def]
    usgs = _job(defs, "usgs")
    assert _models(usgs) == {"stg_usgs__events", "fct_earthquakes", "agg_earthquakes_daily_region"}
    assert not any(k.path[0] == "open_meteo" for k in usgs.asset_layer.executable_asset_keys)


def test_silver_reads_the_open_meteo_assets(defs) -> None:  # type: ignore[no-untyped-def]
    graph = defs.resolve_asset_graph()
    for table, silver in {
        "forecast": "stg_open_meteo__forecast",
        "air_quality": "stg_open_meteo__air_quality",
        "previous_runs": "stg_open_meteo__previous_runs",
        "era5": "stg_open_meteo__era5",
        "cities": "stg_open_meteo__cities",
    }.items():
        assert (
            AssetKey(["open_meteo", table]) in graph.get(AssetKey(["silver", silver])).parent_keys
        )


@pytest.mark.parametrize("environment", ["prod"])
def test_the_code_server_says_which_environment_it_is_in(environment) -> None:  # type: ignore[no-untyped-def]
    """Prod's own values name it, and the name is one the code knows."""
    from lagom_orchestration.environment import ENVIRONMENT_VAR, POLICIES

    env = {e["name"]: e.get("value") for e in _code_server_env(environment)}
    assert env[ENVIRONMENT_VAR] == environment
    assert environment in POLICIES


@pytest.mark.parametrize("environment", ["prod"])
def test_the_run_queue_limits_each_pipeline_tag_to_one_run(defs, environment) -> None:  # type: ignore[no-untyped-def]
    """Two runs that write one pipeline's dlt state must not overlap."""
    import yaml

    values = yaml.safe_load((INFRA / f"dagster-{environment}" / "values.yaml").read_text())
    queue = values["dagsterDaemon"]["runCoordinator"]["config"]["queuedRunCoordinator"]
    limited = {
        (item["key"], item["value"]): item["limit"] for item in queue["tagConcurrencyLimits"]
    }
    used = {
        job.tags["lagom/pipeline"]
        for job in defs.resolve_all_job_defs()
        if job.name in PIPELINE_JOBS
    }
    assert used == {"usgs", "open_meteo"}
    assert limited == {("lagom/pipeline", tag): 1 for tag in used}
    assert queue["maxConcurrentRuns"] == 1


def test_the_maintenance_op_needs_the_environment_and_fails_before_touching_the_lake(  # type: ignore[no-untyped-def]
    defs, monkeypatch
) -> None:
    from dagster import build_op_context

    import lagom_orchestration.definitions as definitions

    def attach() -> None:
        raise AssertionError("the lake was attached")

    monkeypatch.delenv("LAGOM_ENVIRONMENT", raising=False)
    monkeypatch.setattr(definitions, "attach_lake", attach)

    with pytest.raises(RuntimeError, match="LAGOM_ENVIRONMENT is not set"):
        definitions.compact_lake(build_op_context())


def test_the_maintenance_op_passes_the_environments_retention_and_the_clock(  # type: ignore[no-untyped-def]
    defs, monkeypatch, capsys
) -> None:
    from datetime import UTC, datetime
    from unittest.mock import MagicMock

    from dagster import build_op_context

    import lagom_orchestration.definitions as definitions
    from lagom_orchestration.lake import Deleted

    seen = {}

    def retain(connection, retention_days, now, log):  # type: ignore[no-untyped-def]
        seen.update(connection=connection, retention_days=retention_days, now=now)
        log("running: CALL ducklake_merge_adjacent_files('lake')")
        return Deleted(forecasts=12, verdicts=5)

    connection = MagicMock()
    monkeypatch.setenv("LAGOM_ENVIRONMENT", "prod")
    monkeypatch.setattr(definitions, "attach_lake", lambda: connection)
    monkeypatch.setattr(definitions, "retain_and_compact", retain)

    definitions.compact_lake(build_op_context())

    assert seen["connection"] is connection and seen["retention_days"] == 30
    assert abs((datetime.now(UTC) - seen["now"]).total_seconds()) < 60
    connection.close.assert_called_once()
    log = capsys.readouterr().err
    assert "deleted 12 Open-Meteo forecast rows issued more than 30 days ago" in log
    assert "deleted 5 endurance verdict rows issued more than 30 days ago" in log
    # The statements reach the run's log, so a failure there names the one that failed.
    assert "running: CALL ducklake_merge_adjacent_files('lake')" in log


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        ({}, ["build"]),
        ({"lagom/pipeline": "open_meteo"}, ["build"]),
        ({"lagom/dbt-full-refresh": "false"}, ["build"]),
        ({"lagom/dbt-full-refresh": "yes"}, ["build"]),
        ({"lagom/dbt-full-refresh": "true"}, ["build", "--full-refresh"]),
        # A restart of the Open-Meteo history rebuilds whole on its own tag.
        ({"lagom/open-meteo-restart": "true"}, ["build", "--full-refresh"]),
        ({"lagom/open-meteo-restart": "false"}, ["build"]),
        (
            {"lagom/open-meteo-restart": "true", "lagom/dbt-full-refresh": "true"},
            ["build", "--full-refresh"],
        ),
    ],
)
def test_only_a_run_tagged_for_it_rebuilds_the_incremental_models_whole(
    defs, tags, expected
) -> None:  # type: ignore[no-untyped-def]
    from lagom_orchestration.definitions import dbt_build_args

    assert dbt_build_args(tags) == expected


def test_no_job_or_schedule_carries_the_full_refresh_or_the_restart_tag(defs) -> None:  # type: ignore[no-untyped-def]
    from lagom_orchestration.definitions import FULL_REFRESH_TAG, RESTART_TAG

    for tag in (FULL_REFRESH_TAG, RESTART_TAG):
        assert not [j.name for j in defs.resolve_all_job_defs() if tag in j.tags]


def test_the_runbooks_full_refresh_tag_keeps_the_runs_request_and_credentials(defs) -> None:  # type: ignore[no-untyped-def]
    """A Launchpad tag replaces the job's `dagster-k8s/config` whole, not key by key.

    So the value the runbook gives must repeat the run's request and every writer
    variable, and change only the memory limit and DuckDB's. A copy that drifted from the
    code would launch a run without the lake's credentials, or with the normal limit.
    """
    import json

    from lagom_orchestration.definitions import (
        HISTORY_DEADLINE_SECONDS,
        HISTORY_DUCKDB_MEMORY_LIMIT,
        HISTORY_RUN_RESOURCES,
        RUN_RESOURCES,
        WRITER_ENV,
    )

    runbook = (Path(__file__).resolve().parents[3] / "docs" / "runbook.md").read_text()
    section = runbook.split("**Rebuild `fct_conditions_hourly` whole", 1)[1]
    block = re.search(r"```json\n(.+?)\n```", section, re.DOTALL)
    assert block, "the runbook's full-refresh section has no JSON tag value"
    expected = {
        "container_config": {
            "resources": {"requests": RUN_RESOURCES["requests"], "limits": {"memory": "2Gi"}},
            "env": [*WRITER_ENV, {"name": "LAGOM_DUCKDB_MEMORY_LIMIT", "value": "1000MB"}],
        },
        "job_spec_config": {"activeDeadlineSeconds": HISTORY_DEADLINE_SECONDS},
    }
    assert json.loads(block.group(1)) == expected
    # It is the history job's own tag with the limits raised, and the asset it names is
    # one the history job builds.
    history = _job(defs, "open_meteo_history")
    own = json.loads(history.tags["dagster-k8s/config"])
    assert own["job_spec_config"] == expected["job_spec_config"]
    assert own["container_config"]["resources"] == HISTORY_RUN_RESOURCES
    assert own["container_config"]["env"] == [
        *WRITER_ENV,
        {"name": "LAGOM_DUCKDB_MEMORY_LIMIT", "value": HISTORY_DUCKDB_MEMORY_LIMIT},
    ]
    assert AssetKey(["gold", "fct_conditions_hourly"]) in history.asset_layer.executable_asset_keys


def test_the_dbt_step_logs_the_memory_peak_once_dbt_has_finished(  # type: ignore[no-untyped-def]
    defs, monkeypatch
) -> None:
    """The step that ends a usgs or Open-Meteo run that loaded rows: the whole run's peak."""
    from dagster import materialize
    from dagster_dbt import DbtCliResource

    from lagom_orchestration import definitions

    order: list[str] = []

    class _Invocation:
        def stream(self):  # type: ignore[no-untyped-def]
            order.append("dbt")
            return iter(())

    class _Dbt(DbtCliResource):
        def cli(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            return _Invocation()

    monkeypatch.setattr(definitions, "log_memory_peak", lambda context: order.append("peak"))

    result = materialize(
        [definitions.warehouse], resources={"dbt": _Dbt(project_dir=str(WAREHOUSE))}
    )

    assert result.success
    assert order == ["dbt", "peak"]


def _run_job_spec(job):  # type: ignore[no-untyped-def]
    """The Kubernetes Job spec a run of `job` gets, with the instance's run config of the values.

    The same launcher path as `_run_pod_env`, with the instance's `run_k8s_config` as
    infra/dagster-prod/values.yaml writes it, so the job's tag is merged over it as in
    the cluster.
    """
    from unittest.mock import MagicMock

    from dagster._core.code_pointer import ModuleCodePointer
    from dagster._core.origin import JobPythonOrigin, RepositoryPythonOrigin
    from dagster_k8s import K8sRunLauncher
    from dagster_k8s.job import construct_dagster_k8s_job

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("dagster_k8s.launcher.load_kubernetes_config", MagicMock())
        launcher = K8sRunLauncher(
            dagster_home="/opt/dagster/dagster_home",
            instance_config_map="dagster-instance",
            postgres_password_secret="dagster-db",
            service_account_name="dagster",
            job_image="example.invalid/lagom-orchestration:test",
            job_namespace="prod",
            k8s_client_batch_api=MagicMock(),
            k8s_client_core_api=MagicMock(),
            run_k8s_config={
                "job_spec_config": {
                    "backoffLimit": 0,
                    "ttlSecondsAfterFinished": 3600,
                    "activeDeadlineSeconds": 1500,
                }
            },
        )
    repository = RepositoryPythonOrigin(
        executable_path="python",
        code_pointer=ModuleCodePointer("lagom_orchestration.definitions", "defs"),
        container_image="example.invalid/lagom-orchestration:test",
        container_context={"k8s": {"namespace": "prod"}},
    )
    run = DagsterRun(
        job_name=job.name, tags=job.tags, job_code_origin=JobPythonOrigin(job.name, repository)
    )
    context = launcher.get_container_context_for_run(run)
    return construct_dagster_k8s_job(
        job_config=context.get_k8s_job_config(repository.container_image, launcher),
        args=["dagster", "api", "execute_run"],
        job_name="dagster-run-test",
        user_defined_k8s_config=context.run_k8s_config,
    ).spec


def test_only_the_history_and_the_study_run_for_up_to_an_hour(defs) -> None:  # type: ignore[no-untyped-def]
    """Prod's first full history run needed more than the 25 minutes every run gets, and the
    study judges the test months once for each number of components."""
    from lagom_orchestration.definitions import (
        HISTORY_DEADLINE_SECONDS,
        HISTORY_RUN_RESOURCES,
        RUN_RESOURCES,
    )

    for job in defs.resolve_all_job_defs():
        if job.name not in PIPELINE_JOBS | {"dashboards", "source_freshness"}:
            continue
        spec = _run_job_spec(job)
        long = job.name in {"open_meteo_history", "endurance_study"}
        expected = HISTORY_DEADLINE_SECONDS if long else 1500
        assert spec.active_deadline_seconds == expected, job.name
        # The rest of the instance's Job settings stay.
        assert spec.backoff_limit == 0, job.name
        assert spec.ttl_seconds_after_finished == 3600, job.name
        limits = (HISTORY_RUN_RESOURCES if job.name == "open_meteo_history" else RUN_RESOURCES)[
            "limits"
        ]
        assert spec.template.spec.containers[0].resources.limits == limits, job.name
