"""The gold models over the endurance rule seed agree with the engine that reads it (ADR-0058)."""

import re

import duckdb

from lagom_orchestration.endurance.rules import CONVENTIONAL, REPO, RULES_PATH, load_rules

MODEL = REPO / "data" / "warehouse" / "models" / "marts" / "endurance" / "dim_endurance_rule.sql"
REF = re.compile(r"\{\{\s*ref\('endurance_rules'\)\s*\}\}")


def _dimension() -> list[tuple[str, str, str, str, bool]]:
    """`dim_endurance_rule.sql` run over the seed file, with the seed's `ref` for a table.

    dbt is not needed: the model's only jinja is that `ref`, so the SQL the warehouse builds is
    the SQL that runs here, in the dialect of the `lake` target (DuckDB).
    """
    connection = duckdb.connect()
    connection.execute(
        "CREATE TABLE endurance_rules AS "
        "SELECT * FROM read_csv(?, header = true, all_varchar = true)",
        [str(RULES_PATH)],
    )
    connection.execute("ALTER TABLE endurance_rules ALTER limit_value TYPE DOUBLE")
    sql = REF.sub("endurance_rules", MODEL.read_text())
    assert "{{" not in sql
    rows = connection.execute(
        f"SELECT rule_id, severity, sport, heat_region, in_model_a FROM ({sql}) ORDER BY ALL"
    ).fetchall()
    connection.close()
    return rows


def test_the_dimension_has_a_row_for_each_rule_of_the_seed_with_its_mark() -> None:
    rows = _dimension()
    ruleset = load_rules()

    assert len(rows) == len(ruleset.rules) == 20
    assert all(in_model_a is not None for *_, in_model_a in rows)


def test_in_model_a_agrees_with_the_rules_the_engine_gives_model_a() -> None:
    """The conventional inputs are written in the model's SQL and in the engine: this fails if
    either list changes without the other."""
    marked = {rule_id for rule_id, *_, in_model_a in _dimension() if in_model_a}
    engine = {rule.rule_id for rule in load_rules().for_model("A")}

    assert marked == engine
    assert marked  # model A has rules at all
    # A rule is the engine's by its inputs alone, and the SQL's list is the engine's.
    assert {"temperature_c", "precipitation_mm", "wind_speed_kmh", "wind_gusts_kmh"} == set(
        CONVENTIONAL
    )


def test_a_rule_is_marked_by_its_whole_row_not_by_its_rule_id() -> None:
    """Every row of a rule, every severity, sport and region, has the same mark."""
    by_rule: dict[str, set[bool]] = {}
    for rule_id, *_, in_model_a in _dimension():
        by_rule.setdefault(rule_id, set()).add(in_model_a)

    assert all(len(marks) == 1 for marks in by_rule.values())
