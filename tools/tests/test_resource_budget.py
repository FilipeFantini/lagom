from pathlib import Path
from typing import Any

import pytest

from resource_budget import (
    cnpg_violations,
    cnpg_workload,
    is_cnpg_cluster,
    parse_bytes,
    pod_request_bytes,
    pod_spec,
    read_ceiling_bytes,
    replicas,
    violations,
)

MI = 2**20


def container(name: str, memory: str | None = "64Mi", limit: str | None = "128Mi",
              cpu: str | None = "10m") -> dict[str, Any]:  # fmt: skip
    requests = {k: v for k, v in (("memory", memory), ("cpu", cpu)) if v is not None}
    limits = {"memory": limit} if limit is not None else {}
    return {"name": name, "resources": {"requests": requests, "limits": limits}}


@pytest.mark.parametrize(
    ("quantity", "expected"),
    [("64Mi", 64 * MI), ("1Gi", 2**30), ("500M", 500 * 10**6), ("1048576", MI), (2048, 2048)],
)
def test_parse_bytes(quantity: str | int, expected: int) -> None:
    assert parse_bytes(quantity) == expected


def test_parse_bytes_rejects_unknown_unit() -> None:
    with pytest.raises(ValueError, match="unrecognised"):
        parse_bytes("12Xi")


def test_pod_request_sums_regular_containers() -> None:
    spec = {"containers": [container("a", "64Mi"), container("b", "32Mi")]}
    assert pod_request_bytes(spec) == 96 * MI


def test_pod_request_takes_larger_init_container() -> None:
    spec = {
        "initContainers": [container("init", "128Mi")],
        "containers": [container("a", "64Mi"), container("b", "32Mi")],
    }
    assert pod_request_bytes(spec) == 128 * MI


def test_pod_request_counts_missing_request_as_zero() -> None:
    assert pod_request_bytes({"containers": [container("a", memory=None)]}) == 0


def test_violations_name_every_missing_resource() -> None:
    spec = {
        "initContainers": [container("init", cpu=None)],
        "containers": [container("ok"), container("bare", memory=None, limit=None, cpu=None)],
    }
    assert violations("app/Deployment/x", spec) == [
        "app/Deployment/x container init: no CPU request",
        "app/Deployment/x container bare: no memory request, memory limit, CPU request",
    ]


def test_violations_accepts_complete_container() -> None:
    assert violations("x", {"containers": [container("ok")]}) == []


def test_pod_spec_reaches_into_cronjob() -> None:
    inner = {"containers": [container("c")]}
    cronjob = {"kind": "CronJob", "spec": {"jobTemplate": {"spec": {"template": {"spec": inner}}}}}
    assert pod_spec(cronjob) is inner


def test_replicas_default_and_explicit() -> None:
    assert replicas({"kind": "Deployment", "spec": {}}) == 1
    assert replicas({"kind": "Deployment", "spec": {"replicas": 0}}) == 0
    assert replicas({"kind": "DaemonSet", "spec": {}}) == 1


def test_read_ceiling_from_platform(tmp_path: Path) -> None:
    doc = tmp_path / "platform.md"
    doc.write_text("**Ceiling enforced in CI: 2.6 GB of declared requests.** More text.")
    assert read_ceiling_bytes(doc) == int(2.6 * 2**30)


def test_read_ceiling_fails_loudly_when_missing(tmp_path: Path) -> None:
    doc = tmp_path / "platform.md"
    doc.write_text("no ceiling here")
    with pytest.raises(SystemExit):
        read_ceiling_bytes(doc)


def cnpg_cluster(
    instances: int | None = 1, resources: dict[str, Any] | None = None
) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "resources": resources
        if resources is not None
        else {
            "requests": {"cpu": "50m", "memory": "300Mi"},
            "limits": {"memory": "512Mi"},
        }
    }
    if instances is not None:
        spec["instances"] = instances
    return {
        "apiVersion": "postgresql.cnpg.io/v1",
        "kind": "Cluster",
        "metadata": {"name": "postgres"},
        "spec": spec,
    }


def test_is_cnpg_cluster_matches_only_the_cnpg_api() -> None:
    assert is_cnpg_cluster(cnpg_cluster())
    assert not is_cnpg_cluster({**cnpg_cluster(), "apiVersion": "example.com/v1"})
    assert not is_cnpg_cluster({**cnpg_cluster(), "kind": "Pooler"})


@pytest.mark.parametrize(("instances", "expected_mi"), [(1, 300), (3, 900)])
def test_cnpg_workload_multiplies_request_by_instances(instances: int, expected_mi: int) -> None:
    workload = cnpg_workload("postgres-prod", cnpg_cluster(instances))
    assert workload.kind == "Cluster"
    assert workload.replicas == instances
    assert workload.total == expected_mi * MI


def test_cnpg_workload_defaults_to_one_instance() -> None:
    workload = cnpg_workload("postgres-prod", cnpg_cluster(instances=None))
    assert workload.replicas == 1
    assert workload.total == 300 * MI


def test_cnpg_violations_accept_complete_resources() -> None:
    assert cnpg_violations("x", cnpg_cluster()) == []


@pytest.mark.parametrize(
    ("resources", "missing"),
    [
        ({"requests": {"cpu": "50m"}, "limits": {"memory": "512Mi"}}, "memory request"),
        ({"requests": {"cpu": "50m", "memory": "300Mi"}}, "memory limit"),
        ({"requests": {"memory": "300Mi"}, "limits": {"memory": "512Mi"}}, "CPU request"),
    ],
)
def test_cnpg_violations_name_each_missing_resource(
    resources: dict[str, Any], missing: str
) -> None:
    assert cnpg_violations("app/Cluster/postgres", cnpg_cluster(resources=resources)) == [
        f"app/Cluster/postgres spec.resources: no {missing}"
    ]


def test_cnpg_violations_when_resources_absent() -> None:
    cluster = cnpg_cluster()
    del cluster["spec"]["resources"]
    assert cnpg_violations("x", cluster) == [
        "x spec.resources: no memory request, memory limit, CPU request"
    ]


def test_cnpg_null_fields_report_violations_instead_of_crashing() -> None:
    cluster = cnpg_cluster(resources={"requests": None, "limits": None})
    cluster["spec"]["instances"] = None
    assert cnpg_violations("x", cluster) == [
        "x spec.resources: no memory request, memory limit, CPU request"
    ]
    workload = cnpg_workload("app", cluster)
    assert (workload.replicas, workload.total) == (1, 0)


def test_jobs_peak_counts_every_job_at_once() -> None:
    from resource_budget import Workload, jobs_peak_bytes

    run = Workload("dagster-prod", "Job", "dagster-run", 1, 768 * MI)
    hook = Workload("argocd", "Job", "argocd-redis-secret-init", 1, 32 * MI)
    assert jobs_peak_bytes([run, hook]) == 800 * MI
    assert jobs_peak_bytes([]) == 0


def object_store(resources: dict[str, Any] | None) -> dict[str, Any]:
    spec: dict[str, Any] = {"configuration": {"destinationPath": "s3://bucket/"}}
    if resources is not None:
        spec["instanceSidecarConfiguration"] = {"resources": resources}
    return {
        "apiVersion": "barmancloud.cnpg.io/v1",
        "kind": "ObjectStore",
        "metadata": {"name": "r2-backups"},
        "spec": spec,
    }


def backed_up_cluster(instances: int = 1) -> dict[str, Any]:
    cluster = cnpg_cluster(instances)
    cluster["spec"]["plugins"] = [
        {
            "name": "barman-cloud.cloudnative-pg.io",
            "isWALArchiver": True,
            "parameters": {"barmanObjectName": "r2-backups"},
        }
    ]
    return cluster


SIDECAR = {"requests": {"cpu": "10m", "memory": "64Mi"}, "limits": {"memory": "256Mi"}}


@pytest.mark.parametrize(("instances", "expected_mi"), [(1, 364), (2, 728)])
def test_cnpg_workload_adds_the_barman_sidecar_per_instance(
    instances: int, expected_mi: int
) -> None:
    stores = {"r2-backups": object_store(SIDECAR)}
    workload = cnpg_workload("postgres-prod", backed_up_cluster(instances), stores)
    assert workload.total == expected_mi * MI


def test_cnpg_without_plugin_ignores_object_stores() -> None:
    stores = {"r2-backups": object_store(SIDECAR)}
    assert cnpg_workload("app", cnpg_cluster(), stores).total == 300 * MI
    assert cnpg_violations("x", cnpg_cluster(), stores) == []


def test_cnpg_violations_accept_a_complete_sidecar() -> None:
    assert cnpg_violations("x", backed_up_cluster(), {"r2-backups": object_store(SIDECAR)}) == []


def test_cnpg_violations_name_a_sidecar_without_resources() -> None:
    assert cnpg_violations("x", backed_up_cluster(), {"r2-backups": object_store(None)}) == [
        "x ObjectStore r2-backups instanceSidecarConfiguration.resources: "
        "no memory request, memory limit, CPU request"
    ]


def test_cnpg_violations_name_an_object_store_not_rendered() -> None:
    assert cnpg_violations("x", backed_up_cluster(), {}) == [
        "x names ObjectStore 'r2-backups', not rendered by its Application"
    ]


def test_declared_ephemeral_reads_the_annotation() -> None:
    from resource_budget import declared_ephemeral

    app = {
        "metadata": {
            "name": "dagster-prod",
            "annotations": {"lagom.dev/ephemeral-memory-request": "384Mi"},
        }
    }
    workload = declared_ephemeral(app)
    assert workload is not None
    assert (workload.app, workload.kind, workload.total) == (
        "dagster-prod",
        "declared",
        384 * MI,
    )


def test_helm_refuses_a_token_that_is_a_flag() -> None:
    from resource_budget import _helm_token

    assert _helm_token("argocd", "release name") == "argocd"
    with pytest.raises(SystemExit, match="release name"):
        _helm_token("--post-renderer=sh", "release name")


def test_values_file_must_stay_inside_the_repo(tmp_path: Path) -> None:
    from resource_budget import _values_file

    (tmp_path / "values.yaml").write_text("x: 1\n")
    assert _values_file(tmp_path, "values.yaml") == (tmp_path / "values.yaml").resolve()
    with pytest.raises(SystemExit, match="not inside"):
        _values_file(tmp_path, "../outside.yaml")


def test_declared_ephemeral_absent_without_annotation() -> None:
    from resource_budget import declared_ephemeral

    assert declared_ephemeral({"metadata": {"name": "x"}}) is None
    assert declared_ephemeral({"metadata": {"name": "x", "annotations": None}}) is None


def dagster_instance(coordinator: dict[str, Any] | None) -> dict[str, Any]:
    import yaml

    instance = {"run_coordinator": coordinator} if coordinator is not None else {}
    return {
        "kind": "ConfigMap",
        "metadata": {"name": "dagster-instance"},
        "data": {"dagster.yaml": yaml.safe_dump(instance)},
    }


def queued(limit: object) -> dict[str, Any]:
    config: dict[str, Any] = {"tag_concurrency_limits": []}
    if limit is not None:
        config["max_concurrent_runs"] = limit
    return {"class": "QueuedRunCoordinator", "config": config}


def test_run_queue_accepts_one_run_at_a_time() -> None:
    from resource_budget import run_queue_violations

    assert run_queue_violations("dagster-prod", [dagster_instance(queued(1))]) == []


@pytest.mark.parametrize("limit", [-1, 2, 0, None, True, 1.0, "1"])
def test_run_queue_refuses_any_other_limit(limit: object) -> None:
    from resource_budget import run_queue_violations

    assert run_queue_violations("dagster-prod", [dagster_instance(queued(limit))]) == [
        f"dagster-prod ConfigMap dagster-instance: max_concurrent_runs is {limit!r}, "
        "not 1; the budget counts one run at a time"
    ]


def test_run_queue_refuses_a_coordinator_that_does_not_queue() -> None:
    from resource_budget import run_queue_violations

    default = {"class": "DefaultRunCoordinator", "config": {}}
    assert run_queue_violations("x", [dagster_instance(default)]) == [
        "x ConfigMap dagster-instance: run coordinator is not a QueuedRunCoordinator"
    ]
    assert run_queue_violations("x", [dagster_instance(None)]) == [
        "x ConfigMap dagster-instance: run coordinator is not a QueuedRunCoordinator"
    ]


def test_run_queue_refuses_a_run_slot_with_no_instance() -> None:
    from resource_budget import run_queue_violations

    other = {"kind": "ConfigMap", "metadata": {"name": "env"}, "data": {"A": "1"}}
    assert run_queue_violations("x", [other]) == [
        "x declares a run slot but renders no Dagster instance to limit it"
    ]


@pytest.mark.parametrize(("ceiling_mib", "code"), [(166, 0), (100, 1)])
def test_a_total_over_the_ceiling_fails_and_says_by_how_much(
    ceiling_mib: int,
    code: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import resource_budget

    deployment = {
        "kind": "Deployment",
        "metadata": {"name": "web"},
        "spec": {"template": {"spec": {"containers": [container("web", "96Mi")]}}},
    }
    monkeypatch.setattr(
        resource_budget, "load_applications", lambda repo: [{"metadata": {"name": "app"}}]
    )
    monkeypatch.setattr(resource_budget, "render_application", lambda repo, app: [deployment])
    monkeypatch.setattr(resource_budget, "read_ceiling_bytes", lambda doc: ceiling_mib * MI)
    monkeypatch.setattr("sys.argv", ["resource_budget.py", "--repo", str(tmp_path)])
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    # 96 MiB of the Deployment and the 70 MiB of the k3s built-ins.
    assert resource_budget.main() == code
    assert ("Over by 66 MiB: lower a request" in capsys.readouterr().out) == (code == 1)
