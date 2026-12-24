"""The endurance study on a DuckLake on disk (ADR-0065).

One synthetic year of two cities, small enough to reason about: the first two days of every
month. Lisbon is mild; Delhi is hot from April to September. Rain is put where a test needs a
level it can name.
"""

from datetime import UTC, datetime

import numpy as np
import pytest

from lagom_orchestration.endurance.rules import load_rules
from lagom_orchestration.endurance.study import (
    CAUSES,
    INPUTS,
    PROFILE_TABLE,
    REDUCTION_TABLE,
    TEST_MONTHS,
    Moments,
    StudyError,
    _from_matrix,
    _to_matrix,
    compute_and_store,
    rule_causes,
)
from lagom_orchestration.lake import attach_lake

RULESET = load_rules()
NOW = datetime(2026, 12, 1, tzinfo=UTC)
CITIES = {"lisbon": (38.7, -9.1, "Europe/Lisbon", 2), "delhi": (28.6, 77.2, "Asia/Kolkata", 3)}


def _year(connection, *, rain_at: str | None = None) -> None:  # type: ignore[no-untyped-def]
    connection.execute("CREATE SCHEMA IF NOT EXISTS lake.gold")
    connection.execute(
        "CREATE OR REPLACE TABLE lake.gold.dim_endurance_city (city_id VARCHAR, latitude DOUBLE, "
        "longitude DOUBLE, timezone VARCHAR, acsm_heat_region INTEGER)"
    )
    for city, values in CITIES.items():
        connection.execute(
            "INSERT INTO lake.gold.dim_endurance_city VALUES (?, ?, ?, ?, ?)", [city, *values]
        )
    connection.execute(
        f"""
        CREATE OR REPLACE TABLE lake.gold.fct_conditions_hourly AS
        WITH hours AS (
            SELECT city_id, unnest(generate_series(m, m + INTERVAL 47 HOUR, INTERVAL 1 HOUR)) AS ts,
                   -cos((month(m) - 1) / 6.0 * pi()) AS season
            FROM generate_series(TIMESTAMP '2025-12-01', TIMESTAMP '2026-11-01',
                                 INTERVAL 1 MONTH) AS t (m),
                 (VALUES ('lisbon'), ('delhi')) AS c (city_id)
        ),
        waves AS (
            SELECT *, hour(ts) AS h, greatest(0, sin((hour(ts) - 6) / 12.0 * pi())) AS sun
            FROM hours
        )
        SELECT city_id, timezone('UTC', ts) AS valid_at,
               if(city_id = 'delhi', 26 + 8 * season, 12 + 3 * season) + 4 * sun AS temperature_c,
               60 + 10 * cos(h) AS relative_humidity_pct,
               1000 + 5 * sin(h * 2) + day(ts) AS surface_pressure_hpa,
               5 + h % 5 AS wind_speed_kmh, 9 + h % 7 AS wind_gusts_kmh,
               if(ts = TIMESTAMP '{rain_at or "1970-01-01"}', 9.0, (h % 11) / 10.0)
                   AS precipitation_mm,
               0.5 * sun * (3 + season) AS uv_index,
               0.0 + h % 3 AS shortwave_radiation_wm2, 0.0 + h % 2 AS direct_radiation_wm2,
               6.0 + h % 4 AS pm2_5_ugm3, 14.0 + h % 6 AS pm10_ugm3, 55.0 + h AS ozone_ugm3,
               9.0 + h % 8 AS nitrogen_dioxide_ugm3, 3.0 + h % 2 AS sulphur_dioxide_ugm3,
               200.0 + 3 * h AS carbon_monoxide_ugm3
        FROM waves
        """
    )


@pytest.fixture
def lake(tmp_path, monkeypatch):  # type: ignore[no-untyped-def]
    for name, value in {
        "HOME": str(tmp_path),
        "LAGOM_LAKE_CATALOG": f"ducklake:{tmp_path / 'catalog.ducklake'}",
        "LAGOM_LAKE_DATA_PATH": f"{tmp_path / 'data'}/",
        "LAGOM_LAKE_METADATA_SCHEMA": "main",
        "LAGOM_R2_ACCESS_KEY_ID": "test",
        "LAGOM_R2_SECRET_ACCESS_KEY": "test",
        "LAGOM_R2_ENDPOINT": "https://test.invalid",
    }.items():
        monkeypatch.setenv(name, value)
    connection = attach_lake()
    _year(connection)
    yield connection
    connection.close()


def _rows(connection, table: str) -> list[tuple]:  # type: ignore[no-untyped-def,type-arg]
    order = "ORDER BY ALL"
    query = f"SELECT * EXCLUDE (computed_at) FROM lake.gold.{table} {order}"
    return connection.execute(query).fetchall()  # type: ignore[no-any-return]


def test_every_hour_is_counted_once_for_each_sport(lake) -> None:  # type: ignore[no-untyped-def]
    written = compute_and_store(lake, RULESET, NOW)
    assert (written.cities, written.hours) == (2, 2 * 12 * 48)
    totals = lake.execute(
        f"SELECT sport, sum(hours + unjudged_hours), sum(hours) = "
        f"sum(b_favourable + b_caution + b_unfavourable) FROM lake.gold.{PROFILE_TABLE} "
        "GROUP BY sport ORDER BY sport"
    ).fetchall()
    assert totals == [("cycling", 1152, True), ("running", 1152, True)]


def test_an_hour_is_filed_under_the_citys_own_month_hour_and_cause(lake) -> None:  # type: ignore[no-untyped-def]
    # 20:00 UTC on 2026-02-02 is 01:30 on 02-03 in Delhi: local hour 1.
    query = (
        f"SELECT local_month, local_hour, b_unfavourable FROM lake.gold.{PROFILE_TABLE} "
        "WHERE city_id = 'delhi' AND sport = 'running' AND rain_hours > 0"
    )
    compute_and_store(lake, RULESET, NOW)
    assert lake.execute(query).fetchall() == []
    _year(lake, rain_at="2026-02-02 20:00:00")
    compute_and_store(lake, RULESET, NOW)
    assert lake.execute(query).fetchall() == [(2, 1, 1)]


def test_a_rerun_gives_the_same_rows(lake) -> None:  # type: ignore[no-untyped-def]
    compute_and_store(lake, RULESET, NOW)
    first = _rows(lake, PROFILE_TABLE), _rows(lake, REDUCTION_TABLE)
    compute_and_store(lake, RULESET, NOW)
    assert (_rows(lake, PROFILE_TABLE), _rows(lake, REDUCTION_TABLE)) == first


def test_only_the_last_year_is_read(lake) -> None:  # type: ignore[no-untyped-def]
    lake.execute(
        "INSERT INTO lake.gold.fct_conditions_hourly "
        "SELECT * REPLACE (valid_at - INTERVAL 1 YEAR AS valid_at) "
        "FROM lake.gold.fct_conditions_hourly"
    )
    assert compute_and_store(lake, RULESET, NOW).hours == 2 * 12 * 48


def test_every_component_gives_model_b_and_the_test_months_are_the_only_ones_judged(lake) -> None:  # type: ignore[no-untyped-def]
    compute_and_store(lake, RULESET, NOW)
    rows = lake.execute(
        "SELECT components, sum(hours), sum(same_level), max(variance_kept) "
        f"FROM lake.gold.{REDUCTION_TABLE} GROUP BY 1 ORDER BY 1"
    ).fetchall()
    assert [row[0] for row in rows] == list(range(len(INPUTS) + 1))
    assert rows[0][3] is None
    assert rows[-1][3] == pytest.approx(1)
    assert rows[-1][1] == rows[-1][2] > 0
    assert rows[-1][1] <= 2 * 48 * len(TEST_MONTHS)
    variances = [row[3] for row in rows[1:]]
    assert variances == sorted(variances)


def test_a_failure_keeps_the_tables_of_the_last_run(lake, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from lagom_orchestration.endurance import study

    compute_and_store(lake, RULESET, NOW)
    before = _rows(lake, PROFILE_TABLE)
    _year(lake, rain_at="2026-02-02 20:00:00")
    replace = study._replace

    def fail_on_the_second(connection, table, *args):  # type: ignore[no-untyped-def]
        if REDUCTION_TABLE in table:
            raise RuntimeError("stopped")
        replace(connection, table, *args)

    monkeypatch.setattr(study, "_replace", fail_on_the_second)
    with pytest.raises(RuntimeError, match="stopped"):
        compute_and_store(lake, RULESET, NOW)
    assert _rows(lake, PROFILE_TABLE) == before


def test_an_hour_with_a_missing_input_is_unjudged_and_never_approved(lake) -> None:  # type: ignore[no-untyped-def]
    lake.execute("UPDATE lake.gold.fct_conditions_hourly SET uv_index = NULL")
    with pytest.raises(StudyError, match="nothing to fit"):
        compute_and_store(lake, RULESET, NOW)
    lake.execute(
        "UPDATE lake.gold.fct_conditions_hourly SET uv_index = 1 + hour(valid_at) % 3 "
        "WHERE city_id = 'lisbon'"
    )
    compute_and_store(lake, RULESET, NOW)
    approved = lake.execute(
        f"SELECT sum(b_favourable), sum(unjudged_hours) > 0 FROM lake.gold.{PROFILE_TABLE} "
        "WHERE city_id = 'delhi'"
    ).fetchone()
    assert approved == (0, True)


def test_an_empty_year_is_an_error(lake) -> None:  # type: ignore[no-untyped-def]
    lake.execute("DELETE FROM lake.gold.fct_conditions_hourly")
    with pytest.raises(StudyError, match="no rows"):
        compute_and_store(lake, RULESET, NOW)


def test_the_transform_is_undone_and_an_input_that_never_varies_is_an_error() -> None:
    rng = np.random.default_rng(7)
    frame = {name: rng.uniform(1, 90, 200) for name in INPUTS}
    back = _from_matrix(_to_matrix(frame))
    assert all(np.allclose(back[name], frame[name]) for name in INPUTS)
    moments = Moments()
    moments.add(_to_matrix({**frame, "ozone_ugm3": np.full(200, 5.0)}))
    with pytest.raises(StudyError, match="ozone_ugm3"):
        moments.fit()


def test_the_share_kept_never_passes_one_when_inputs_repeat_each_other() -> None:
    rng = np.random.default_rng(1)
    for _ in range(50):
        moments = Moments()
        moments.add(rng.normal(size=(200, 3)) @ rng.normal(size=(3, len(INPUTS))))
        kept = moments.fit().variance_kept
        assert (np.diff(kept) >= 0).all()
        assert kept[-1] == 1


def test_every_rule_has_a_cause(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    assert set(rule_causes(RULESET)) == {rule.rule_id for rule in RULESET.rules}
    monkeypatch.delitem(CAUSES, "uv_index")
    with pytest.raises(StudyError, match="uv_index"):
        rule_causes(RULESET)
