"""Every schema the lake is given is a layer (ADR-0008, ADR-0064).

The lake holds bronze (dlt's loads), silver and gold (dbt's models, and gold also the tables a
Python asset writes beside them), and `seeds` (dbt's reference tables, ADR-0058). dbt's own
nodes are held to that by macros/generate_schema_name.sql; this test holds every other place a
schema is named: dbt's configuration and sources, each source's dlt dataset, and the Python
constants that name a schema. The endurance verdicts once went to a schema of their own because
nothing held those places.
"""

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[3]
WAREHOUSE = REPO / "data" / "warehouse"
LAYERS = {"bronze", "silver", "gold", "seeds"}
# The one name outside the layers, and why: the schema the verdicts are moved out of, read only
# by the move (lagom_orchestration/verdicts.py). It goes with the move.
LEGACY = {("lagom_orchestration/verdicts.py", "LEGACY_VERDICT_SCHEMA"): "endurance"}
SQL_SCHEMA = re.compile(r"""\bschema\s*=\s*['"]([^'"]+)['"]""")


def _project_schemas(node: Any, path: str) -> Iterator[tuple[str, str]]:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "+schema":
                yield f"dbt_project.yml {path}", str(value)
            else:
                yield from _project_schemas(value, f"{path}.{key}")


def dbt_schemas() -> Iterator[tuple[str, str]]:
    yield from _project_schemas(yaml.safe_load((WAREHOUSE / "dbt_project.yml").read_text()), "")
    for path in sorted((WAREHOUSE / "models").rglob("*.yml")):
        document = yaml.safe_load(path.read_text()) or {}
        where = str(path.relative_to(REPO))
        for source in document.get("sources", []):
            yield f"{where} source {source['name']}", source.get("schema", source["name"])
        for model in document.get("models", []):
            schema = (model.get("config") or {}).get("schema")
            if schema is not None:
                yield f"{where} model {model['name']}", schema
    for path in sorted((WAREHOUSE / "models").rglob("*.sql")):
        for schema in SQL_SCHEMA.findall(path.read_text()):
            yield str(path.relative_to(REPO)), schema


def dlt_schemas() -> Iterator[tuple[str, str]]:
    for path in sorted((REPO / "data" / "sources").glob("*/ingestion/source.yaml")):
        document = yaml.safe_load(path.read_text())
        yield str(path.relative_to(REPO)), document["ingestion"]["dataset_name"]


def python_schemas() -> Iterator[tuple[tuple[str, str], str]]:
    roots = [REPO / "data" / "orchestration" / "lagom_orchestration", REPO / "data" / "sources"]
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            # Our code only: not the tests, and not a virtual environment (`.venv`), which CI
            # creates inside each source's folder and whose libraries name their own schemas.
            inside = path.relative_to(root).parts
            if "tests" in inside or any(part.startswith(".") for part in inside):
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Constant):
                    continue
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id.endswith("_SCHEMA"):
                        where = str(path.relative_to(root.parent))
                        yield (where, target.id), str(node.value.value)


def test_dbt_names_only_layers() -> None:
    found = list(dbt_schemas())
    assert {schema for _, schema in found} == {"bronze", "silver", "gold", "seeds"}
    assert [(where, s) for where, s in found if s not in LAYERS] == []


def test_every_dlt_dataset_is_bronze() -> None:
    found = list(dlt_schemas())
    assert found, "no source.yaml found: the glob no longer matches the layout"
    assert [(where, s) for where, s in found if s != "bronze"] == []


def test_every_schema_constant_in_python_is_a_layer() -> None:
    found = dict(python_schemas())
    assert found, "no *_SCHEMA constant found: the scan no longer matches the code"
    outside = {key: schema for key, schema in found.items() if schema not in LAYERS}
    assert outside == LEGACY
