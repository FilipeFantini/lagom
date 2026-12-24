"""The gate on the portal's boards: what a wrong render of them fails with (ADR-0066).

The comparison is tested with rows written out; the queries, with the boards' own SQL and the
check's over the same made-up gold. CI then checks a real render over the fixture lake.
"""

import copy
import random
import re
from datetime import UTC, datetime, timedelta
from itertools import product
from pathlib import Path
from typing import Any

import duckdb
import pytest
import yaml
from check_boards import PORTAL_CHECKS, _rows, check_portal, compare_portal

CHARTS = Path(__file__).resolve().parents[1] / "charts"

GOLD: dict[str, list[dict[str, Any]]] = {
    "headline": [{"left_out": 57, "first_day": "1 May 2026", "share": 0.57}],
    "cities": [
        {"city_name": "Cairo", "good_hours": 7.4, "has_good_hour": True, "main_cause": "heat"},
        {"city_name": "Delhi", "good_hours": 0.0, "has_good_hour": False, "main_cause": None},
    ],
}


def _shown() -> dict[str, list[dict[str, Any]]]:
    return copy.deepcopy(GOLD)


def test_an_equal_render_passes_and_a_quotient_may_differ_in_its_last_digit() -> None:
    shown = _shown()
    shown["headline"][0]["share"] += 1e-12
    assert compare_portal(shown, GOLD) == []


@pytest.mark.parametrize(
    ("query", "row", "column", "value"),
    [
        ("headline", 0, "left_out", 58),
        ("headline", 0, "first_day", "2 May 2026"),
        ("headline", 0, "share", 0.5701),
        ("cities", 1, "good_hours", None),
        ("cities", 1, "main_cause", "air"),
        ("cities", 0, "has_good_hour", False),
    ],
)
def test_one_wrong_value_is_named(query: str, row: int, column: str, value: object) -> None:
    shown = _shown()
    shown[query][row][column] = value
    (failure,) = compare_portal(shown, GOLD)
    assert failure.startswith(f"{query}: row {row + 1}, {column}: ")


def test_rows_out_of_order_missing_or_without_a_column_fail() -> None:
    swapped = _shown()
    swapped["cities"].reverse()
    assert "cities: row 1" in compare_portal(swapped, GOLD)[0]
    short = _shown()
    short["cities"].pop()
    assert compare_portal(short, GOLD) == ["cities: the board has 1 rows, gold has 2"]
    narrow = _shown()
    del narrow["cities"][0]["main_cause"]
    assert "main_cause" in compare_portal(narrow, GOLD)[0]


def test_an_empty_query_and_one_the_check_does_not_know_fail() -> None:
    empty = _shown()
    empty["cities"] = []
    assert any("cities" in failure for failure in compare_portal(empty, GOLD))
    more = {**_shown(), "new_chart": [{"a": 1}]}
    assert "change both" in compare_portal(more, GOLD)[0]


def test_the_checks_never_read_the_boards_own_sql() -> None:
    """A second opinion that is a copy proves nothing."""
    assert set(PORTAL_CHECKS) == {"index", "endurance"}
    assert all("queries." not in sql for board in PORTAL_CHECKS.values() for sql in board.values())


# The boards' own SQL against the check's, on made-up gold -----------------------------------------


def _literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, datetime):
        return f"TIMESTAMPTZ '{value.isoformat()}'"
    if isinstance(value, list):
        return f"[{', '.join(map(_literal, value))}]::VARCHAR[]"
    return repr(value)


def _fill(connection: duckdb.DuckDBPyConnection, table: str, rows: list[list[Any]]) -> None:
    """One statement for thousands of rows: a hundred times faster than `executemany`."""
    values = ", ".join(f"({', '.join(map(_literal, row))})" for row in rows)
    connection.execute(f"INSERT INTO lake.gold.{table} VALUES {values}")


def _gold(seed: int) -> duckdb.DuckDBPyConnection:
    """A year of five cities with small counts, so that best hours, months and causes tie.

    Cairo never has a good hour, London is never held back, Delhi's hours are all
    equal to the one two before, Nairobi has months and hours with no judged hour, and Oslo is
    followed but not drawn.
    """
    pick = random.Random(seed)
    connection = duckdb.connect()
    connection.execute("SET TimeZone = 'Pacific/Auckland'")
    connection.execute("ATTACH ':memory:' AS lake")
    connection.execute("CREATE SCHEMA lake.gold")
    connection.execute(
        "CREATE TABLE lake.gold.dim_endurance_city AS FROM (VALUES "
        "('cairo', 'Cairo', 'EG', 'Africa/Cairo'), ('london', 'London', 'GB', 'Europe/London'), "
        "('delhi', 'Delhi', 'IN', 'Asia/Kolkata'), ('nairobi', 'Nairobi', 'KE', 'Africa/Nairobi'), "
        "('oslo', 'Oslo', 'NO', 'Europe/Oslo')) AS t (city_id, city_name, country_code, timezone)"
    )
    connection.execute(
        "CREATE TABLE lake.gold.fct_endurance_study_profile (city_id VARCHAR, sport VARCHAR, "
        "local_month INTEGER, local_hour INTEGER, hours BIGINT, a_favourable BIGINT, "
        "b_favourable BIGINT, b_caution BIGINT, b_unfavourable BIGINT, "
        "a_favourable_b_caution BIGINT, a_favourable_b_unfavourable BIGINT, heat_hours BIGINT, "
        "air_hours BIGINT, sun_hours BIGINT, wind_hours BIGINT, rain_hours BIGINT, "
        "cold_hours BIGINT, window_from TIMESTAMPTZ, window_to TIMESTAMPTZ)"
    )
    window = [datetime(2025, 12, 21, tzinfo=UTC), datetime(2026, 12, 20, 23, tzinfo=UTC)]
    rows: list[list[Any]] = []
    for city, sport, month, hour in product(
        ("cairo", "london", "delhi", "nairobi", "oslo"),
        ("running", "cycling"),
        range(1, 13),
        range(24),
    ):
        total = pick.choice([0, 2, 2, 2]) if city == "nairobi" else 2
        good = 0 if city == "cairo" else pick.randint(0, total)
        bad = pick.randint(0, total - good)
        caution = total - good - bad
        lost = [pick.randint(0, caution), pick.randint(0, bad)]
        causes = [0] * 6 if city == "london" else [pick.randint(0, 1) for _ in range(6)]
        counts = [total, good + sum(lost), good, caution, bad, *lost, *causes]
        if city == "delhi" and hour > 1:
            counts = rows[-2][4:17]
        rows.append([city, sport, month, hour, *counts, *window])
    _fill(connection, "fct_endurance_study_profile", rows)
    connection.execute(
        "CREATE TABLE lake.gold.fct_endurance_study_reduction (city_id VARCHAR, "
        "components INTEGER, variance_kept DOUBLE, hours BIGINT, same_level BIGINT)"
    )
    kept = [None, 0.6, 0.94, 0.95, 1.0]
    _fill(
        connection,
        "fct_endurance_study_reduction",
        [
            [city, k, kept[k], 0 if city == "oslo" else 4, 0 if city == "oslo" else level]
            for city in ("cairo", "london", "delhi", "nairobi", "oslo")
            for k, level in ((k, 4 if k == 4 else pick.randint(1, 4)) for k in range(5))
        ],
    )
    connection.execute(
        "CREATE TABLE lake.gold.fct_endurance_verdict_hourly (city_id VARCHAR, "
        "valid_at TIMESTAMPTZ, model VARCHAR, sport VARCHAR, issued_at TIMESTAMPTZ, "
        "level VARCHAR, deciding_rules VARCHAR[])"
    )
    issue = datetime(2026, 12, 20, 12, tzinfo=UTC)
    rules = ["heat_wbgt", "air_us_aqi", "uv", "wind_running", "gust_running", "rain", "cold"]
    verdicts: list[list[Any]] = []
    for city, model, sport, hour in product(
        ("cairo", "london", "delhi", "oslo"), "AB", ("running", "cycling"), range(56)
    ):
        # London missed the newest issue: its hours start 6 hours earlier.
        issued = issue - timedelta(hours=6 if city == "london" else 0)
        level = pick.choice(["favourable", "caution", "unfavourable", None])
        why = pick.sample(rules, pick.randint(1, 3)) if level not in ("favourable", None) else []
        verdicts.append([city, issued + timedelta(hours=hour), model, sport, issued, level, why])
    _fill(connection, "fct_endurance_verdict_hourly", verdicts)
    connection.execute(
        "CREATE TABLE lake.gold.fct_earthquakes (event_id VARCHAR, event_time TIMESTAMPTZ, "
        "magnitude DOUBLE, place VARCHAR, latitude DOUBLE, longitude DOUBLE, depth_class VARCHAR)"
    )
    newest = datetime(2026, 11, 10, 12, tzinfo=UTC)
    _fill(
        connection,
        "fct_earthquakes",
        [
            [
                f"q{n}",
                newest - timedelta(hours=pick.randint(0, 40 * 24)),
                pick.choice([1.0, 2.4, 2.5, 5.0, 5.0]),
                f"place {n}",
                pick.choice([-70.0, -66.0, 0.04, 74.0, 74.1]),
                pick.uniform(-180, 180),
                "shallow",
            ]
            for n in range(80)
        ],
    )
    return connection


def _board_rows(
    connection: duckdb.DuckDBPyConnection, board: str, change: tuple[str, str] | None = None
) -> dict[str, list[dict[str, Any]]]:
    """The board's own SQL, put together as dct does it: a `ref()` is the gold table, and a
    `{{ queries.x }}` is a subquery that carries the query's name."""
    text = (CHARTS / f"{board}.yml").read_text()
    if change:
        assert change[0] in text
        text = text.replace(*change)
    sql = {name: query["sql"] for name, query in yaml.safe_load(text)["queries"].items()}

    def render(name: str) -> str:
        plain = re.sub(r"\{\{\s*ref\('(\w+)'\)\s*\}\}", r"lake.gold.\1", sql[name])
        return re.sub(
            r"\{\{\s*queries\.(\w+)\s*\}\}", lambda m: f"({render(m[1])}) AS {m[1]}", plain
        )

    connection.execute("SET TimeZone = 'UTC'")  # as dct runs its queries
    return {name: _rows(connection, render(name)) for name in PORTAL_CHECKS[board]}


def _failures(seed: int, board: str, change: tuple[str, str] | None = None) -> list[str]:
    with _gold(seed) as connection:
        shown = _board_rows(connection, board, change)
        connection.execute("SET TimeZone = 'Pacific/Auckland'")  # the check may run anywhere
        return check_portal(board)(shown, connection)


@pytest.mark.parametrize("board", sorted(PORTAL_CHECKS))
@pytest.mark.parametrize("seed", range(8))
def test_the_boards_sql_and_the_checks_agree_whatever_the_ties(board: str, seed: int) -> None:
    assert _failures(seed, board) == []


@pytest.mark.parametrize(
    ("board", "change", "named"),
    [
        ("endurance", ("interval 48 hour", "interval 47 hour"), "next_hours"),
        ("endurance", (">= 0.05", ">= 0.95"), "cities"),
        ("endurance", ("bad_share, local_hour", "bad_share, local_hour desc"), "cities"),
        ("endurance", ("variance_kept >= 0.95", "variance_kept > 0.95"), "reduction_at_95"),
        ("endurance", ("order by hours desc, cause)", "order by hours, cause)"), "cities"),
        ("endurance", ("limit 18", "limit 2"), "hardest"),
        ("endurance", ("else 'unknown' end", "else 'good' end"), "next_hours"),
        ("index", ("- 29 as first_day", "- 30 as first_day"), "earthquakes"),
        ("index", ("magnitude >= 2.5", "magnitude > 2.5"), "dots"),
    ],
)
def test_a_board_that_counts_another_way_fails(
    board: str, change: tuple[str, str], named: str
) -> None:
    found = [failure for seed in range(4) for failure in _failures(seed, board, change)]
    assert any(failure.startswith(f"{named}: ") for failure in found)


def test_the_made_up_gold_has_the_cases_it_claims() -> None:
    with _gold(0) as connection:
        rows = _board_rows(connection, "endurance")
    cities = {row["city_name"]: row for row in rows["cities"]}
    assert cities["Cairo"]["has_good_hour"] is False and cities["Cairo"]["good_hours"] == 0
    assert cities["London"]["main_cause"] is None
    assert "Oslo" in cities and all(row["city_name"] != "Oslo" for row in rows["promise"])
    assert "unknown" in {row["level"] for row in rows["next_hours"]}
    london = [row["step"] for row in rows["next_hours"] if row["city_name"] == "London"]
    assert london == list(range(48))
    assert rows["reduction_at_95"][0]["components"] == 3
