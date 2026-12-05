"""The Atlas's check, on a gold built by hand with the cases a real one has.

No lake and no network, as test_check_boards.py. The board's own SQL runs here too: its
queries are read from `charts/endurance_atlas.yml` and run against the same in-memory gold, so
the check's second way of reading gold is compared with the board's on data with ties, a
window across the 48-hour edge, hours not judged and a city with no verdicts.
"""

import copy
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest
import yaml
from check_boards import (
    ATLAS_QUERIES,
    AtlasGold,
    compare_atlas,
    load_rendered,
    read_atlas_gold,
    run,
)

HERE = Path(__file__).parent
BOARD = HERE.parent / "charts" / "endurance_atlas.yml"
FIXTURE = HERE / "fixtures" / "endurance_atlas.data.json"
ISSUE = datetime(2026, 11, 28, 12, tzinfo=UTC)
HOURS = 56  # 8 hours past the 48 of the Atlas

# A series is the level of each hour from the issue: F favourable, C caution, U unfavourable,
# N not judged, each with the rules that decided it after a colon (`U:rain,heat_wbgt`),
# separated by spaces; `F*5` repeats a token.
SERIES: dict[tuple[str, str, str], str] = {
    # Alpha, running: a window of 30 hours (0 to 29), 2 unfavourable hours, 3 not judged, and
    # a window of 15 hours (35 to 49, 13 of them inside the 48). A judged the 5 hours of
    # unfavourable and not judged favourable, so B is worse in the 2 unfavourable ones only.
    ("alpha", "B", "running"): "F*30 U:heat_wbgt,air_us_aqi U:heat_wbgt N*3 F*15 C*6",
    ("alpha", "A", "running"): "F*30 F*2 F*3 F*15 C*6",
    # Alpha, cycling: wind is a rule A has, so the unfavourable hour 5 is no difference; the
    # caution hour 11 is UV, which A lacks.
    ("alpha", "B", "cycling"): "F*5 U:wind_cycling F*5 C:uv F*44",
    ("alpha", "A", "cycling"): "F*5 U:wind_cycling F*5 F*45",
    # Beta, running: two windows of 6 hours (the earlier one is the longest of them), rain and
    # heat each deciding 2 unfavourable hours (the first by name, heat), and a window that
    # starts at hour 47 and runs 9 hours: 1 hour inside the 48, and the longest window that
    # starts inside them.
    ("beta", "B", "running"): "F*6 U:rain C*2 F*6 U:heat_wbgt U:rain U:heat_wbgt C*29 F*9",
    ("beta", "A", "running"): "F*6 U:rain C*2 F*6 U:rain U:rain U:rain C*29 F*9",
    # Beta, cycling: no favourable hour and no unfavourable one; B is worse than A in all.
    ("beta", "B", "cycling"): "C:heat_wbgt*56",
    ("beta", "A", "cycling"): "F*56",
}
CITIES = [
    # city_id, name, country, koppen, region, latitude, longitude
    ("alpha", "Alpha", "AA", "Cfb", 1, 10.123, 20.456),
    ("beta", "Beta", "BB", "BSh", 2, -30.5, 100.987),
    ("gamma", "Gamma", "GG", "Af", 3, 0.0, 0.0),  # no verdicts: the board lists no such city
]
RULES = [
    ("heat_wbgt", False),
    ("air_us_aqi", False),
    ("uv", False),
    ("rain", True),
    ("wind_cycling", True),
    ("wind_running", True),
]


def _tokens(series: str) -> list[tuple[str | None, list[str]]]:
    levels = {"F": "favourable", "C": "caution", "U": "unfavourable", "N": None}
    out: list[tuple[str | None, list[str]]] = []
    for token in series.split():
        head, _, count = token.partition("*")
        code, _, rules = head.partition(":")
        out += [(levels[code], rules.split(",") if rules else [])] * (int(count) if count else 1)
    return out


def _hours(city: str, model: str, sport: str) -> list[tuple[str | None, list[str]]]:
    hours = _tokens(SERIES[(city, model, sport)])
    assert len(hours) == HOURS, (city, model, sport, len(hours))
    return hours


@pytest.fixture
def connection() -> Iterator[duckdb.DuckDBPyConnection]:
    connection = duckdb.connect()
    connection.execute("ATTACH ':memory:' AS lake")
    connection.execute("CREATE SCHEMA lake.gold")
    connection.execute(
        "CREATE TABLE lake.gold.fct_endurance_verdict_hourly (city_id VARCHAR, "
        "valid_at TIMESTAMPTZ, model VARCHAR, sport VARCHAR, issued_at TIMESTAMPTZ, "
        "level VARCHAR, deciding_rules VARCHAR[], unjudged_rules VARCHAR[])"
    )
    for (city, model, sport), _ in SERIES.items():
        for hour, (level, rules) in enumerate(_hours(city, model, sport)):
            connection.execute(
                "INSERT INTO lake.gold.fct_endurance_verdict_hourly "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [city, ISSUE + timedelta(hours=hour), model, sport, ISSUE, level, rules, []],
            )
    connection.execute(
        "CREATE TABLE lake.gold.fct_endurance_window (city_id VARCHAR, model VARCHAR, "
        "sport VARCHAR, issued_at TIMESTAMPTZ, window_start TIMESTAMPTZ, "
        "window_end TIMESTAMPTZ, hours BIGINT)"
    )
    for (city, model, sport), _ in SERIES.items():
        # The windows, found by a walk over the hours: no SQL, so no shared mistake.
        start: int | None = None
        levels = [level for level, _ in _hours(city, model, sport)] + [None]
        for hour, level in enumerate(levels):
            if level == "favourable" and start is None:
                start = hour
            if level != "favourable" and start is not None:
                connection.execute(
                    "INSERT INTO lake.gold.fct_endurance_window VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [
                        city, model, sport, ISSUE, ISSUE + timedelta(hours=start),
                        ISSUE + timedelta(hours=hour), hour - start,
                    ],
                )  # fmt: skip
                start = None
    connection.execute(
        "CREATE TABLE lake.gold.dim_endurance_city (city_id VARCHAR, city_name VARCHAR, "
        "country_code VARCHAR, koppen_class VARCHAR, acsm_heat_region INTEGER, "
        "latitude DOUBLE, longitude DOUBLE)"
    )
    for place in CITIES:
        connection.execute(
            "INSERT INTO lake.gold.dim_endurance_city VALUES (?, ?, ?, ?, ?, ?, ?)", place
        )
    connection.execute(
        "CREATE TABLE lake.gold.dim_endurance_rule (rule_id VARCHAR, in_model_a BOOLEAN)"
    )
    for rule in RULES:
        connection.execute("INSERT INTO lake.gold.dim_endurance_rule VALUES (?, ?)", rule)
    yield connection
    connection.close()


def board_queries(
    connection: duckdb.DuckDBPyConnection, text: str | None = None
) -> dict[str, list[dict[str, Any]]]:
    """The rows the board's own SQL gives on this gold, for the queries it draws.

    dct puts a `{{ queries.x }}` in as a subquery that carries the name of the query, and a
    `ref()` is the gold table; this does the same. `text` is the board's YAML when it is not
    the committed one.
    """
    board = yaml.safe_load(BOARD.read_text() if text is None else text)
    sql = {name: query["sql"] for name, query in board["queries"].items()}

    def render(name: str) -> str:
        text = re.sub(r"\{\{\s*ref\('(\w+)'\)\s*\}\}", r"lake.gold.\1", sql[name])
        return re.sub(
            r"\{\{\s*queries\.(\w+)\s*\}\}", lambda m: f"({render(m[1])}) AS {m[1]}", text
        )

    out: dict[str, list[dict[str, Any]]] = {}
    for name in ATLAS_QUERIES:
        cursor = connection.execute(render(name))
        columns = [column[0] for column in cursor.description]
        out[name] = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
    return out


@pytest.fixture
def gold(connection: duckdb.DuckDBPyConnection) -> AtlasGold:
    return read_atlas_gold(connection)


@pytest.fixture
def queries(connection: duckdb.DuckDBPyConnection) -> dict[str, list[dict[str, Any]]]:
    return board_queries(connection)


def test_gold_is_read_from_the_windows_and_the_rules(gold: AtlasGold) -> None:
    assert gold.kpis == {
        "cities_judged": 2,
        "cities_followed": 3,
        "oldest_issue": "2026-11-28 12:00",
        "newest_issue": "2026-11-28 12:00",
    }
    alpha, beta = gold.cities["running"]
    # Alpha: 30 favourable hours at the start and 13 of the next 15 inside the 48; its longest
    # window is the first. Two unfavourable hours by heat, one of them by air as well.
    assert alpha["city_name"] == "Alpha"
    assert (alpha["favourable_24h"], alpha["favourable_48h"]) == (24, 43)
    assert (alpha["longest_start"], alpha["longest_hours"]) == ("2026-11-28 12:00", 30)
    assert (alpha["top_unfavourable_rule"], alpha["top_unfavourable_hours"]) == ("heat_wbgt", 2)
    # Beta: the window at hour 47 gives 1 hour inside the 48 and is the longest that starts
    # inside them (9 hours, from 2026-11-30 11:00); the two of 6 hours are shorter. Rain and
    # heat tie at 2 hours: the first by name.
    assert beta["city_name"] == "Beta"
    assert (beta["favourable_24h"], beta["favourable_48h"]) == (12, 13)
    assert (beta["longest_start"], beta["longest_hours"]) == ("2026-11-30 11:00", 9)
    assert (beta["top_unfavourable_rule"], beta["top_unfavourable_hours"]) == ("heat_wbgt", 2)
    # 96 hours: B is worse in 2, and not judged in 3 where A judged (neither agree nor worse).
    assert gold.agreement["running"] == {"sport": "running", "hours": 96, "agree": 91, "b_worse": 2}
    assert gold.worse_by_rule["running"] == [
        {"rule_id": "heat_wbgt", "hours": 2},
        {"rule_id": "air_us_aqi", "hours": 1},
        {"rule_id": "uv", "hours": 0},
    ]
    assert gold.worse_by_rule["cycling"] == [
        {"rule_id": "heat_wbgt", "hours": 48},
        {"rule_id": "uv", "hours": 1},
        {"rule_id": "air_us_aqi", "hours": 0},
    ]


def test_the_boards_own_sql_agrees_with_gold_on_hand_made_data(
    queries: dict[str, list[dict[str, Any]]], gold: AtlasGold
) -> None:
    assert compare_atlas(queries, gold) == []


def test_the_data_has_every_case_it_claims(queries: dict[str, list[dict[str, Any]]]) -> None:
    # A city with no verdicts is not on the board; a city with no unfavourable hour has no
    # rule to name, and one with no favourable hour has no window.
    assert [row["city_name"] for row in queries["running_cities"]] == ["Alpha", "Beta"]
    beta_cycling = next(r for r in queries["cycling_cities"] if r["city_name"] == "Beta")
    assert beta_cycling["top_unfavourable_rule"] is None
    assert beta_cycling["favourable_48h"] == 0 and beta_cycling["longest_start"] is None
    # The rules A lacks are listed even when they decided no hour.
    assert {row["rule_id"]: row["hours"] for row in queries["running_worse_by_rule"]} == {
        "heat_wbgt": 2,
        "air_us_aqi": 1,
        "uv": 0,
    }


def test_the_cities_are_ordered_by_favourable_hours_then_name(
    queries: dict[str, list[dict[str, Any]]],
) -> None:
    assert [r["favourable_24h"] for r in queries["running_cities"]] == [24, 12]
    assert [r["favourable_24h"] for r in queries["cycling_cities"]] == [22, 0]


def test_a_count_off_by_one_hour_fails(
    queries: dict[str, list[dict[str, Any]]], gold: AtlasGold
) -> None:
    queries["running_cities"][0]["favourable_48h"] += 1
    failures = compare_atlas(queries, gold)
    assert any(f.startswith("running cities: row 1") and "favourable_48h" in f for f in failures)


@pytest.mark.parametrize("hours", [47, 49])
def test_a_horizon_that_is_not_48_hours_fails(
    connection: duckdb.DuckDBPyConnection, gold: AtlasGold, hours: int
) -> None:
    text = BOARD.read_text().replace("interval 48 hour", f"interval {hours} hour")
    assert text != BOARD.read_text()
    assert compare_atlas(board_queries(connection, text), gold) != []


def test_a_24_hour_column_of_25_hours_fails(
    connection: duckdb.DuckDBPyConnection, gold: AtlasGold
) -> None:
    text = BOARD.read_text().replace("interval 24 hour", "interval 25 hour")
    assert compare_atlas(board_queries(connection, text), gold) != []


def test_a_longest_window_that_is_not_the_longest_fails(
    queries: dict[str, list[dict[str, Any]]], gold: AtlasGold
) -> None:
    queries["running_cities"][0]["longest_hours"] = 15
    queries["running_cities"][0]["longest_start"] = "2026-11-29 23:00"
    assert any("running cities: row 1" in f for f in compare_atlas(queries, gold))


def test_a_rule_named_by_a_tie_broken_the_other_way_fails(
    queries: dict[str, list[dict[str, Any]]], gold: AtlasGold
) -> None:
    queries["running_cities"][1]["top_unfavourable_rule"] = "rain"
    assert any("running cities: row 2" in f for f in compare_atlas(queries, gold))


def test_cities_in_another_order_fail(
    queries: dict[str, list[dict[str, Any]]], gold: AtlasGold
) -> None:
    queries["running_cities"].reverse()
    assert any(f.startswith("running cities: row 1") for f in compare_atlas(queries, gold))


def test_a_city_dropped_from_a_sport_fails(
    queries: dict[str, list[dict[str, Any]]], gold: AtlasGold
) -> None:
    queries["cycling_cities"].pop()
    assert "cycling cities: the board has 1 rows, gold has 2" in compare_atlas(queries, gold)


def test_a_wrong_coordinate_fails(
    queries: dict[str, list[dict[str, Any]]], gold: AtlasGold
) -> None:
    queries["running_cities"][0]["latitude"] = 11.0
    assert any(f.startswith("running cities: row 1") for f in compare_atlas(queries, gold))


def test_a_wrong_headline_fails(queries: dict[str, list[dict[str, Any]]], gold: AtlasGold) -> None:
    queries["kpis"][0]["cities_judged"] = 3
    queries["kpis"][0]["oldest_issue"] = "2026-11-28 10:00"
    failures = compare_atlas(queries, gold)
    assert any(f.startswith("kpis: row 1") for f in failures)


def test_agreement_that_counts_one_hour_too_many_fails(
    queries: dict[str, list[dict[str, Any]]], gold: AtlasGold
) -> None:
    queries["running_agreement"][0]["agree"] += 1
    assert any(f.startswith("running agreement: row 1") for f in compare_atlas(queries, gold))


def test_a_share_that_is_not_the_quotient_of_its_counts_fails(
    queries: dict[str, list[dict[str, Any]]], gold: AtlasGold
) -> None:
    queries["cycling_agreement"][0]["b_worse_share"] = 0.5
    assert any("cycling agreement: b_worse_share" in f for f in compare_atlas(queries, gold))


def test_hours_where_b_is_worse_by_a_rule_a_lacks_are_counted_for_each_rule(
    queries: dict[str, list[dict[str, Any]]], gold: AtlasGold
) -> None:
    queries["running_worse_by_rule"][0]["hours"] += 1
    assert any(f.startswith("running worse by rule: row 1") for f in compare_atlas(queries, gold))


def test_a_rule_missing_from_the_worse_chart_fails(
    queries: dict[str, list[dict[str, Any]]], gold: AtlasGold
) -> None:
    queries["cycling_worse_by_rule"].pop()
    failures = compare_atlas(queries, gold)
    assert any(f.startswith("cycling worse by rule: the board has 2 rows") for f in failures)


def test_a_query_with_no_rows_fails_even_though_dct_exits_zero(
    queries: dict[str, list[dict[str, Any]]], gold: AtlasGold
) -> None:
    queries["cycling_cities"] = []
    failures = compare_atlas(queries, gold)
    assert (
        "query 'cycling_cities' returned no rows: dct renders an empty chart and exits 0"
        in failures
    )


def test_a_query_missing_from_the_render_fails(
    queries: dict[str, list[dict[str, Any]]], gold: AtlasGold
) -> None:
    del queries["running_agreement"]
    assert compare_atlas(queries, gold) == ["queries missing from the render: running_agreement"]


def test_an_empty_gold_fails_even_when_the_board_agrees() -> None:
    kpis: dict[str, Any] = {
        "cities_judged": 0,
        "cities_followed": 0,
        "oldest_issue": None,
        "newest_issue": None,
    }
    gold = AtlasGold(kpis, {"running": [], "cycling": []}, {}, {"running": [], "cycling": []})
    queries: dict[str, list[dict[str, Any]]] = {name: [{"x": 1}] for name in ATLAS_QUERIES}
    queries["kpis"] = [kpis]
    assert "gold has no verdicts: there is nothing to show" in compare_atlas(queries, gold)


def test_run_checks_the_atlas_by_its_id(
    tmp_path: Path,
    connection: duckdb.DuckDBPyConnection,
    queries: dict[str, list[dict[str, Any]]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    from test_check_boards import write_render

    path = write_render(tmp_path / "a.json", "endurance_atlas", queries)
    assert run([path], connection) == 0
    assert capsys.readouterr().out.startswith("OK endurance_atlas")
    broken = copy.deepcopy(queries)
    broken["running_cities"][0]["favourable_24h"] = 0
    path = write_render(tmp_path / "b.json", "endurance_atlas", broken)
    assert run([path], connection) == 1
    assert "FAIL endurance_atlas: running cities: row 1" in capsys.readouterr().err


def test_the_real_render_of_the_ci_fixture_is_readable_and_has_every_drawn_query() -> None:
    # tests/fixtures/endurance_atlas.data.json is `dct render --format data` on the CI fixture
    # lake (data/warehouse/ci): it pins the format the check reads and what the fixture shows.
    board, queries = load_rendered(FIXTURE)
    assert board == "endurance_atlas"
    assert set(queries) == set(ATLAS_QUERIES)
    assert all(queries[name] for name in ATLAS_QUERIES)
    assert queries["kpis"][0]["cities_judged"] == 2
    madrid, delhi = queries["running_cities"]
    assert (madrid["city_name"], delhi["city_name"]) == ("Madrid", "Delhi")
    # The fixture reaches every branch of the table: hours favourable only after the first 24,
    # a rule that set "unfavourable" by wind and one by air quality, and hours where B is worse.
    assert all(row["favourable_48h"] > row["favourable_24h"] > 0 for row in (madrid, delhi))
    assert {madrid["top_unfavourable_rule"], delhi["top_unfavourable_rule"]} == {
        "gust_running",
        "air_us_aqi",
    }
    assert queries["running_agreement"][0]["b_worse"] > 0
    assert all(row["hours"] > 0 for row in queries["running_worse_by_rule"][:2])
