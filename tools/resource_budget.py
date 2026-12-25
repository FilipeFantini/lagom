"""Resource budget check for everything Argo CD applies to the cluster.

Renders every Application in infra/apps/ the way Argo CD does, then
enforces engineering-protocol.md §16.5:

1. Every container, init containers included, declares a memory request, a
   memory limit, and a CPU request.
2. Resident memory requests, plus the components k3s installs itself, plus
   every ephemeral job at once, fit within the ceiling stated in
   docs/platform.md.

CloudNativePG Cluster objects (postgresql.cnpg.io/v1) are counted too. Their
Pods are created by the operator at runtime, so no Pod spec exists in Git to
inspect; the Cluster's spec.resources is what the operator copies into every
instance, and spec.instances is the replica count. Rule 1 applies to
spec.resources as if it were a single container.

A Cluster that backs up through the Barman Cloud plugin also runs the
plugin's sidecar in every instance Pod. Its resources are declared on the
ObjectStore (barmancloud.cnpg.io/v1) the Cluster names in spec.plugins, so
the sidecar's request is added to each instance, and rule 1 applies to it. The
ObjectStore must be rendered by the same Application as the Cluster.

Pods a controller creates at run time from no rendered spec, such as Dagster's
runs, are declared on their Application with the annotation
`lagom.dev/ephemeral-memory-request` and counted as one ephemeral job each.
That count is true only while one run at a time can start, so an Application
that declares it must render a Dagster instance whose run queue allows exactly
one run (`max_concurrent_runs: 1`, ADR-0046); anything else is a violation.

Exits 1 on any violation. Run from anywhere:

    uv run --project tools python tools/resource_budget.py
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

REPO_URL = "https://github.com/FilipeFantini/lagom.git"
CEILING_PATTERN = re.compile(r"Ceiling enforced in CI: ([0-9.]+) GB of declared requests")

# Requests counted per Pod replica. A DaemonSet counts once: one node today.
RESIDENT_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Pod"}
EPHEMERAL_KINDS = {"Job", "CronJob"}
CNPG_API_VERSION = "postgresql.cnpg.io/v1"
OBJECT_STORE_API_VERSION = "barmancloud.cnpg.io/v1"
BARMAN_PLUGIN = "barman-cloud.cloudnative-pg.io"
EPHEMERAL_ANNOTATION = "lagom.dev/ephemeral-memory-request"
QUEUED_RUN_COORDINATOR = "QueuedRunCoordinator"
# The runs an annotation counts: one at a time per Application (ADR-0046).
RUN_SLOTS = 1

_BINARY = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40}
_DECIMAL = {"k": 10**3, "M": 10**6, "G": 10**9, "T": 10**12}
MI = 2**20


def parse_bytes(quantity: str | int) -> int:
    """Convert a Kubernetes memory quantity ("64Mi", "1G", "1048576") to bytes."""
    text = str(quantity).strip()
    for suffix, factor in {**_BINARY, **_DECIMAL}.items():
        if text.endswith(suffix):
            return int(float(text[: -len(suffix)]) * factor)
    try:
        return int(float(text))
    except ValueError:
        raise ValueError(f"unrecognised memory quantity: {quantity!r}") from None


def pod_spec(doc: dict[str, Any]) -> dict[str, Any]:
    """Return the Pod spec inside any workload kind."""
    kind = doc["kind"]
    if kind == "Pod":
        spec: dict[str, Any] = doc["spec"]
    elif kind == "CronJob":
        spec = doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    else:
        spec = doc["spec"]["template"]["spec"]
    return spec


def _containers(spec: dict[str, Any], key: str) -> list[dict[str, Any]]:
    containers: list[dict[str, Any]] = spec.get(key) or []
    return containers


def _memory_request(container: dict[str, Any]) -> int:
    value = ((container.get("resources") or {}).get("requests") or {}).get("memory")
    return parse_bytes(value) if value is not None else 0


def pod_request_bytes(spec: dict[str, Any]) -> int:
    """Memory the scheduler reserves for one Pod.

    Init containers run one at a time before the others, so the Pod needs the
    larger of the biggest init container and the sum of the regular ones.
    """
    regular = sum(_memory_request(c) for c in _containers(spec, "containers"))
    init = max((_memory_request(c) for c in _containers(spec, "initContainers")), default=0)
    return max(regular, init)


def _missing_resources(resources: dict[str, Any] | None) -> list[str]:
    """Name each of the three required resources that `resources` does not declare."""
    requests = (resources or {}).get("requests") or {}
    limits = (resources or {}).get("limits") or {}
    return [
        name
        for name, present in (
            ("memory request", "memory" in requests),
            ("memory limit", "memory" in limits),
            ("CPU request", "cpu" in requests),
        )
        if not present
    ]


def violations(label: str, spec: dict[str, Any]) -> list[str]:
    """List every container in the Pod spec that misses a required resource."""
    found = []
    for key in ("initContainers", "containers"):
        for container in _containers(spec, key):
            missing = _missing_resources(container.get("resources"))
            if missing:
                found.append(f"{label} container {container['name']}: no {', '.join(missing)}")
    return found


def is_cnpg_cluster(doc: dict[str, Any]) -> bool:
    return doc.get("apiVersion") == CNPG_API_VERSION and doc.get("kind") == "Cluster"


def is_object_store(doc: dict[str, Any]) -> bool:
    return doc.get("apiVersion") == OBJECT_STORE_API_VERSION and doc.get("kind") == "ObjectStore"


def barman_object_stores(doc: dict[str, Any]) -> list[str]:
    """Names of the ObjectStores a Cluster's Barman Cloud plugin entries point at."""
    return [
        (plugin.get("parameters") or {}).get("barmanObjectName", "")
        for plugin in doc["spec"].get("plugins") or []
        if plugin.get("name") == BARMAN_PLUGIN
    ]


def _sidecar_resources(store: dict[str, Any]) -> dict[str, Any] | None:
    sidecar = (store.get("spec") or {}).get("instanceSidecarConfiguration") or {}
    resources: dict[str, Any] | None = sidecar.get("resources")
    return resources


def cnpg_violations(
    label: str, doc: dict[str, Any], stores: dict[str, dict[str, Any]] | None = None
) -> list[str]:
    """List the required resources a CloudNativePG Cluster, or its sidecar, does not declare."""
    found = []
    missing = _missing_resources(doc["spec"].get("resources"))
    if missing:
        found.append(f"{label} spec.resources: no {', '.join(missing)}")
    for name in barman_object_stores(doc):
        store = (stores or {}).get(name)
        if store is None:
            found.append(f"{label} names ObjectStore {name!r}, not rendered by its Application")
            continue
        missing = _missing_resources(_sidecar_resources(store))
        if missing:
            found.append(
                f"{label} ObjectStore {name} instanceSidecarConfiguration.resources: "
                f"no {', '.join(missing)}"
            )
    return found


def cnpg_workload(
    app: str, doc: dict[str, Any], stores: dict[str, dict[str, Any]] | None = None
) -> Workload:
    """A Cluster as a resident workload: `instances` Pods, each requesting spec.resources
    plus the request of every Barman Cloud sidecar it runs."""
    spec = doc["spec"]
    per_instance = _memory_request({"resources": spec.get("resources")})
    for name in barman_object_stores(doc):
        store = (stores or {}).get(name)
        if store is not None:
            per_instance += _memory_request({"resources": _sidecar_resources(store)})
    return Workload(
        app,
        "Cluster",
        doc["metadata"]["name"],
        1 if spec.get("instances") is None else spec["instances"],
        per_instance,
    )


def declared_ephemeral(app: dict[str, Any]) -> Workload | None:
    """The run-time Pods an Application declares, as one ephemeral job."""
    annotations = app["metadata"].get("annotations") or {}
    value = annotations.get(EPHEMERAL_ANNOTATION)
    if value is None:
        return None
    return Workload(app["metadata"]["name"], "declared", "runs", 1, parse_bytes(value))


def run_queue_violations(label: str, docs: list[dict[str, Any]]) -> list[str]:
    """Check that an Application which declares a run slot limits runs to that slot.

    The annotation counts one run's memory. Dagster's run queue decides how
    many runs start at once; its default is no limit, so a second source with
    its own tag, or a run launched with none, would run beside the first and
    the budget would not show it. The instance configuration is the ConfigMap
    whose `dagster.yaml` the daemon reads.
    """
    instances = [
        doc
        for doc in docs
        if doc.get("kind") == "ConfigMap" and "dagster.yaml" in (doc.get("data") or {})
    ]
    if not instances:
        return [f"{label} declares a run slot but renders no Dagster instance to limit it"]
    found = []
    for config_map in instances:
        name = f"{label} ConfigMap {config_map['metadata']['name']}"
        instance = yaml.safe_load(config_map["data"]["dagster.yaml"]) or {}
        coordinator = instance.get("run_coordinator") or {}
        if coordinator.get("class") != QUEUED_RUN_COORDINATOR:
            found.append(f"{name}: run coordinator is not a {QUEUED_RUN_COORDINATOR}")
            continue
        limit = (coordinator.get("config") or {}).get("max_concurrent_runs")
        # `type(...) is int`: YAML's `true` and `1.0` compare equal to 1 in Python.
        if type(limit) is not int or limit != RUN_SLOTS:
            found.append(
                f"{name}: max_concurrent_runs is {limit!r}, not {RUN_SLOTS}; "
                "the budget counts one run at a time"
            )
    return found


def replicas(doc: dict[str, Any]) -> int:
    if doc["kind"] in {"Deployment", "StatefulSet", "ReplicaSet"}:
        count: int = doc["spec"].get("replicas", 1)
        return count
    return 1


def read_ceiling_bytes(platform_doc: Path) -> int:
    """The ceiling is stated once, in platform.md; GB there means GiB."""
    match = CEILING_PATTERN.search(platform_doc.read_text())
    if match is None:
        raise SystemExit(f"ceiling sentence not found in {platform_doc}")
    return int(float(match.group(1)) * 2**30)


def _load_yaml(text: str) -> list[dict[str, Any]]:
    return [doc for doc in yaml.safe_load_all(text) if doc]


def _helm_token(value: object, label: str) -> str:
    """One helm CLI argument. A leading `-` would be a flag, not a name.

    `helm template --post-renderer=...` runs a program. Release name, chart,
    repository, version and namespace all come from the Application, which a
    pull request can change, so none of them may look like a flag.
    """
    if (
        not isinstance(value, str)
        or not value
        or value.startswith("-")
        or any(char in value for char in "\r\n\x00")
    ):
        raise SystemExit(f"{label} {value!r} is not a safe helm argument")
    return value


def _values_file(repo: Path, relative: str) -> Path:
    """A values path that stays inside `repo` after `..` is resolved."""
    if relative.startswith(("-", "/")) or "\x00" in relative:
        raise SystemExit(f"value file {relative!r} is not inside this repository")
    root = repo.resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise SystemExit(f"value file {relative!r} is not inside this repository")
    return path


def _render_chart(
    repo: Path, source: dict[str, Any], namespace: str, refs: set[str]
) -> list[dict[str, Any]]:
    helm = source.get("helm") or {}
    unsupported = {"values", "valuesObject", "parameters"} & helm.keys()
    if unsupported:
        raise SystemExit(f"chart {source['chart']}: inline {sorted(unsupported)} not supported")
    chart = _helm_token(source["chart"], "chart")
    command = [
        "helm", "template", _helm_token(helm.get("releaseName", chart), "release name"), chart,
        "--repo", _helm_token(source["repoURL"], "chart repository"),
        "--version", _helm_token(source["targetRevision"], "chart version"),
        "--namespace", _helm_token(namespace, "namespace"),
    ]  # fmt: skip
    for value_file in helm.get("valueFiles", []):
        ref, _, relative = value_file.removeprefix("$").partition("/")
        if not value_file.startswith("$") or ref not in refs:
            raise SystemExit(f"chart {source['chart']}: value file {value_file} not from this repo")
        command += ["--values", str(_values_file(repo, relative))]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise SystemExit(f"helm template failed for {source['chart']}:\n{result.stderr}")
    return _load_yaml(result.stdout)


def render_application(repo: Path, app: dict[str, Any]) -> list[dict[str, Any]]:
    """Render an Application's sources into the manifests Argo CD would apply."""
    spec = app["spec"]
    sources: list[dict[str, Any]] = spec.get("sources") or [spec["source"]]
    namespace = spec["destination"].get("namespace", "default")
    refs = {s["ref"] for s in sources if "ref" in s and s["repoURL"] == REPO_URL}
    docs: list[dict[str, Any]] = []
    for source in sources:
        if "chart" in source:
            docs += _render_chart(repo, source, namespace, refs)
        elif "path" in source:
            if source["repoURL"] != REPO_URL:
                raise SystemExit(f"{app['metadata']['name']}: path source outside this repo")
            for path in sorted((repo / source["path"]).glob("*.y*ml")):
                docs += _load_yaml(path.read_text())
        elif "ref" not in source:
            raise SystemExit(f"{app['metadata']['name']}: source with neither chart nor path")
    return docs


def load_applications(repo: Path) -> list[dict[str, Any]]:
    """Every Argo CD Application in infra/apps/, in file order."""
    return [
        doc
        for app_file in sorted((repo / "infra/apps").glob("*.y*ml"))
        for doc in _load_yaml(app_file.read_text())
        if doc.get("kind") == "Application"
    ]


@dataclass(frozen=True)
class Workload:
    app: str
    kind: str
    name: str
    replicas: int
    request: int

    @property
    def total(self) -> int:
        return self.request * self.replicas


def jobs_peak_bytes(ephemeral: list[Workload]) -> int:
    """Memory every ephemeral job requests if all of them run at the same time.

    Counting only the largest job assumes no two ever overlap, and nothing
    enforces that: a Dagster run and the Argo CD chart's hook Job are
    scheduled apart, and either can start while the other runs. The sum is the peak
    the scheduler may really have to place. It overstates jobs whose
    schedules never meet, which is the safe error for a memory gate.
    """
    return sum(w.total for w in ephemeral)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument(
        "--k3s-builtins-mi",
        type=int,
        # CoreDNS's request, the only component k3s still installs (ADR-0021).
        default=70,
        help="requests of components k3s installs outside Git (platform.md, Resource budget)",
    )
    args = parser.parse_args()
    repo: Path = args.repo

    ceiling = read_ceiling_bytes(repo / "docs/platform.md")
    resident: list[Workload] = []
    ephemeral: list[Workload] = []
    problems: list[str] = []

    for app in load_applications(repo):
        app_name = app["metadata"]["name"]
        declared = declared_ephemeral(app)
        docs = render_application(repo, app)
        if declared is not None:
            ephemeral.append(declared)
            problems += run_queue_violations(app_name, docs)
        stores = {d["metadata"]["name"]: d for d in docs if is_object_store(d)}
        for doc in docs:
            if is_cnpg_cluster(doc):
                label = f"{app_name}/Cluster/{doc['metadata']['name']}"
                problems += cnpg_violations(label, doc, stores)
                resident.append(cnpg_workload(app_name, doc, stores))
                continue
            kind = doc.get("kind")
            if kind not in RESIDENT_KINDS | EPHEMERAL_KINDS:
                continue
            spec = pod_spec(doc)
            label = f"{app_name}/{kind}/{doc['metadata']['name']}"
            problems += violations(label, spec)
            workload = Workload(
                app_name, kind, doc["metadata"]["name"], replicas(doc), pod_request_bytes(spec)
            )
            (resident if kind in RESIDENT_KINDS else ephemeral).append(workload)

    builtins = args.k3s_builtins_mi * MI
    jobs = jobs_peak_bytes(ephemeral)
    total = sum(w.total for w in resident) + builtins + jobs

    lines = ["| Application | Kind | Name | Replicas | Request (MiB) |", "|---|---|---|---|---|"]
    for w in sorted(resident, key=lambda w: w.total, reverse=True):
        lines.append(f"| {w.app} | {w.kind} | {w.name} | {w.replicas} | {w.total / MI:.0f} |")
    lines += [
        f"| k3s built-ins | — | outside Git | — | {builtins / MI:.0f} |",
        f"| ephemeral jobs, all at once | — | {len(ephemeral)} | — | {jobs / MI:.0f} |",
        f"| **Total** | | | | **{total / MI:.0f}** of {ceiling / MI:.0f} ceiling |",
    ]
    status = "within" if total <= ceiling else "OVER"
    report = "\n".join(
        ["## Resource budget", "", *lines, "", f"**{status} budget**: {total / MI:.0f} MiB"]
    )
    if total > ceiling:
        report += (
            f"\n\nOver by {(total - ceiling) / MI:.0f} MiB: lower a request in the table. Raising "
            "the ceiling in docs/platform.md (Resource budget) is the operator's decision."
        )
    if problems:
        report += "\n\n### Violations\n\n" + "\n".join(f"- {p}" for p in problems)
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as handle:
            handle.write(report + "\n")
    return 1 if problems or total > ceiling else 0


if __name__ == "__main__":
    sys.exit(main())
