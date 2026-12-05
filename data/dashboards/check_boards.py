"""The gate on a rendered board: what `dct render` does not fail on.

`dct render` exits 0 when a query returns no rows (a warning only), and it
cannot know whether a number on the page is the one the warehouse holds. This
reads what a render computed (`dct render --format data`) and compares it with
gold in the same lake:

- no query on the board returned zero rows;
- every column of every query the earthquakes board draws, from the headline
  figures to each circle on the map and each row of the table, equals what
  gold holds over the same window;
- the same for every query of the Global Endurance Atlas: the headline, each
  city of the map and the table for running and for cycling, how often models A
  and B agree, and the rules behind the hours B is worse.

Only the rendered rows are compared. Not compared: the constant `usgs_page`
label of the table, the board's static text, and how a chart draws its rows
(the look is reviewed by eye).

Gold is read by queries of this file, written apart from the board's, from
`fct_earthquakes` and, where it has the figure, from the aggregate
`agg_earthquakes_daily_region`: the count of magnitude 4.0 or more, the events
per UTC day and the top regions come from the aggregate, so the board's own path
(the fact table) is checked against a second one.

The Atlas's figures are read from gold by queries of this file written another way than
the board's, where gold allows it: a city's favourable hours are counted from the windows
(`fct_endurance_window`), not the hours the board counts them in; the rule that most often
made an hour unfavourable is looked for in each of `dim_endurance_rule`'s rules; and the
levels of models A and B are paired by grouping, not by a join.

Usage, with the same LAGOM_LAKE_* and LAGOM_R2_* variables the render used:

    python check_boards.py earthquakes.data.json [...]

Exit 0 when every board passes; 1 with one line per failure otherwise.
"""

import json
import math
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
from lagom_orchestration.lake import attach_lake

Row = dict[str, Any]
Rows = list[Row]
Queries = Mapping[str, Rows]

# The earthquakes board's window, in UTC days up to the latest earthquake in
# gold. It is written in the board's `base` query too; the check restates it
# on purpose, because the check is the second opinion.
WINDOW_DAYS = 30
FCT = "lake.gold.fct_earthquakes"
AGG = "lake.gold.agg_earthquakes_daily_region"
UTC_MINUTE = "'%Y-%m-%d %H:%M'"
NO_REGION = "'(no place given)'"
TOP_REGIONS = 15
LARGEST_ROWS = 100
# A share is a quotient of two counts; the board's SQL and this file divide in
# different types.
SHARE_TOLERANCE = 1e-9

# The queries the earthquakes board draws. One that is missing from the render
# means the board was changed without the check.
EARTHQUAKES_QUERIES = (
    "kpis",
    "daily",
    "by_magnitude_class",
    "by_depth_class",
    "top_regions",
    "on_map",
    "largest",
)


# The queries the Atlas board draws (the intermediate queries it builds them from are not in a
# render). One that is missing means the board was changed without the check.
ATLAS_QUERIES = (
    "kpis",
    "running_cities",
    "cycling_cities",
    "running_agreement",
    "cycling_agreement",
    "running_worse_by_rule",
    "cycling_worse_by_rule",
)
SPORTS = ("running", "cycling")
ATLAS_HOURS = 48
ATLAS_SHORT_HOURS = 24
VERDICT = "lake.gold.fct_endurance_verdict_hourly"
WINDOW = "lake.gold.fct_endurance_window"
CITY = "lake.gold.dim_endurance_city"
RULE = "lake.gold.dim_endurance_rule"
LEVELS = "['favourable', 'caution', 'unfavourable']"


class CheckError(Exception):
    """The input is not something the check can read."""


@dataclass(frozen=True)
class Gold:
    """What gold holds for the board's window, in the shape the board draws it."""

    kpis: Row
    events_by_day: Mapping[str, int]
    daily: Rows
    by_magnitude_class: Rows
    by_depth_class: Rows
    top_regions: Rows
    on_map: Rows
    largest: Rows

    @property
    def events(self) -> int:
        return int(self.kpis["events"])


def load_rendered(path: Path) -> tuple[str, dict[str, Rows]]:
    """The board's id and its queries' rows, from a `dct render --format data` file."""
    try:
        document = json.loads(path.read_text())
        queries = {name: query["rows"] for name, query in document["queries"].items()}
        return str(document["id"]), queries
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise CheckError(f"{path}: not a dct data render ({error!r})") from error


def _rows(connection: duckdb.DuckDBPyConnection, sql: str) -> Rows:
    cursor = connection.execute(sql)
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def read_gold(connection: duckdb.DuckDBPyConnection) -> Gold:
    """Gold's figures for the earthquakes board's window, computed from gold alone."""
    day = "cast(event_time at time zone 'UTC' as date)"
    latest_day = f"(select cast(max(event_time at time zone 'UTC') as date) from {FCT})"
    first_day = f"({latest_day} - {WINDOW_DAYS - 1})"
    in_fct = f"{day} >= {first_day}"
    in_agg = f"event_date >= {first_day}"
    event_utc = f"strftime(event_time at time zone 'UTC', {UTC_MINUTE})"
    region = f"coalesce(region, {NO_REGION})"

    (kpi,) = _rows(
        connection,
        f"select count(*) as events, max(magnitude) as largest, "
        f"count(*) filter (where is_reviewed) as reviewed, "
        f"strftime(max(event_time) at time zone 'UTC', {UTC_MINUTE}) as last_event, "
        f"strftime(max(updated_at) at time zone 'UTC', {UTC_MINUTE}) as last_revision "
        f"from {FCT} where {in_fct}",
    )
    (agg,) = _rows(
        connection,
        f"select coalesce(sum(count_magnitude_4_plus), 0) as m4_plus from {AGG} where {in_agg}",
    )
    events = int(kpi["events"])
    kpis = {
        "events": events,
        "largest": kpi["largest"],
        "m4_plus": int(agg["m4_plus"]),
        "reviewed_share": kpi["reviewed"] / events if events else None,
        "last_event": kpi["last_event"],
        "last_revision": kpi["last_revision"],
    }
    by_day = _rows(
        connection,
        f"select strftime(event_date, '%Y-%m-%d') as day, sum(event_count) as events "
        f"from {AGG} where {in_agg} group by 1",
    )
    return Gold(
        kpis=kpis,
        events_by_day={row["day"]: int(row["events"]) for row in by_day},
        daily=_rows(
            connection,
            f"select strftime(event_time at time zone 'UTC', '%Y-%m-%d') as day, magnitude_class, "
            f"min(min(magnitude)) over (partition by magnitude_class) as class_floor, "
            f"count(*) as events from {FCT} where {in_fct} group by 1, 2 order by 3, 1",
        ),
        by_magnitude_class=_rows(
            connection,
            f"select magnitude_class, count(*) as events, min(magnitude) as lowest "
            f"from {FCT} where {in_fct} group by 1 order by 3",
        ),
        by_depth_class=_rows(
            connection,
            f"select depth_class, count(*) as events, min(depth_km) as shallowest "
            f"from {FCT} where {in_fct} group by 1 order by 3",
        ),
        # From the aggregate, summed per region: a second path to the same counts.
        top_regions=_rows(
            connection,
            f"select {region} as region, cast(sum(event_count) as bigint) as events "
            f"from {AGG} where {in_agg} group by 1 order by 2 desc, 1 limit {TOP_REGIONS}",
        ),
        on_map=_rows(
            connection,
            f"select event_id, place, round(latitude, 1) as latitude, "
            f"round(longitude, 1) as longitude, magnitude, magnitude_class, "
            f"depth_km, {event_utc} as event_utc, url, power(magnitude - 3, 2) as circle_size "
            f"from {FCT} where {in_fct} and magnitude >= 4 order by event_id",
        ),
        largest=_rows(
            connection,
            f"select {event_utc} as event_utc, magnitude, magnitude_class, {region} as region, "
            f"place, depth_km, depth_class, status, url from {FCT} where {in_fct} "
            f"order by magnitude desc, event_utc desc, event_id limit {LARGEST_ROWS}",
        ),
    )


@dataclass(frozen=True)
class AtlasGold:
    """What gold holds for the Atlas's next 48 hours, in the shape the board draws it."""

    kpis: Row
    cities: Mapping[str, Rows]
    # The counts of each sport's agreement; the board's shares are compared apart.
    agreement: Mapping[str, Row]
    worse_by_rule: Mapping[str, Rows]


def read_atlas_gold(connection: duckdb.DuckDBPyConnection) -> AtlasGold:
    """Gold's figures for the Atlas, computed from gold alone and not as the board does."""

    def minute(column: str) -> str:
        return f"strftime({column} at time zone 'UTC', {UTC_MINUTE})"

    (kpis,) = _rows(
        connection,
        f"select count(distinct city_id) as cities_judged, "
        f"(select count(*) from {CITY}) as cities_followed, "
        f"{minute('min(issued_at)')} as oldest_issue, "
        f"{minute('max(issued_at)')} as newest_issue from {VERDICT} where model = 'A'",
    )
    # Each city's favourable hours are counted from its windows: the hours of every window
    # inside [issue, issue + 24 hours) and [issue, issue + 48 hours). `greatest` and `least`
    # skip a null, so a city with no window (the left join's null row) is left out first.
    overlap = (
        "coalesce(sum(case when w.window_start is null then 0 else "
        "greatest(0, date_diff('hour', greatest(w.window_start, c.issued_at), "
        "least(w.window_end, c.issued_at + interval %d hour))) end), 0)"
    )
    cities = _rows(
        connection,
        f"""
        with horizon as (
            select distinct city_id, sport, issued_at from {VERDICT}
            where model = 'B' and valid_at < issued_at + interval {ATLAS_HOURS} hour
        ),
        counted as (
            select c.city_id, c.sport,
                   {overlap % ATLAS_SHORT_HOURS} as favourable_24h,
                   {overlap % ATLAS_HOURS} as favourable_48h
            from horizon as c
            left join {WINDOW} as w
                on w.city_id = c.city_id and w.sport = c.sport and w.model = 'B'
            group by c.city_id, c.sport
        ),
        longest as (
            select w.city_id, w.sport, w.window_start, w.hours
            from {WINDOW} as w
            inner join horizon as c on w.city_id = c.city_id and w.sport = c.sport
            where w.model = 'B' and w.window_start < c.issued_at + interval {ATLAS_HOURS} hour
            qualify row_number() over (
                partition by w.city_id, w.sport order by w.hours desc, w.window_start) = 1
        ),
        unfavourable as (
            select v.city_id, v.sport, r.rule_id, count(*) as hours
            from {VERDICT} as v
            cross join (select distinct rule_id from {RULE}) as r
            where v.model = 'B' and v.level = 'unfavourable'
                and v.valid_at < v.issued_at + interval {ATLAS_HOURS} hour
                and list_contains(v.deciding_rules, r.rule_id)
            group by v.city_id, v.sport, r.rule_id
            qualify row_number() over (
                partition by v.city_id, v.sport order by count(*) desc, r.rule_id) = 1
        )
        select d.city_name, d.country_code, d.koppen_class, d.acsm_heat_region,
               counted.favourable_24h::bigint as favourable_24h,
               counted.favourable_48h::bigint as favourable_48h,
               {minute("longest.window_start")} as longest_start,
               longest.hours as longest_hours,
               unfavourable.rule_id as top_unfavourable_rule,
               unfavourable.hours as top_unfavourable_hours,
               d.city_id, round(d.latitude, 2) as latitude, round(d.longitude, 2) as longitude,
               counted.sport
        from counted
        inner join {CITY} as d on d.city_id = counted.city_id
        left join longest on longest.city_id = counted.city_id and longest.sport = counted.sport
        left join unfavourable
            on unfavourable.city_id = counted.city_id and unfavourable.sport = counted.sport
        order by counted.sport, favourable_24h desc, d.city_name, d.city_id
        """,
    )
    # Models A and B on each city, hour and sport, side by side, from one grouped read.
    paired = f"""
        with hours as (
            select city_id, valid_at, sport,
                   max(list_position({LEVELS}, level) - 1) filter (where model = 'A') as a_rank,
                   max(list_position({LEVELS}, level) - 1) filter (where model = 'B') as b_rank,
                   any_value(deciding_rules) filter (where model = 'B') as b_rules,
                   max(issued_at) as issued_at
            from {VERDICT} group by city_id, valid_at, sport having count(distinct model) = 2
        )
        select * from hours where valid_at < issued_at + interval {ATLAS_HOURS} hour
    """
    agreement = _rows(
        connection,
        f"select sport, count(*) as hours, "
        f"count(*) filter (where a_rank is not distinct from b_rank) as agree, "
        f"count(*) filter (where b_rank > a_rank) as b_worse from ({paired}) group by sport",
    )
    worse = _rows(
        connection,
        f"select r.rule_id, s.sport, count(h.sport) as hours "
        f"from (select distinct rule_id from {RULE} where not in_model_a) as r "
        f"cross join (select unnest(['running', 'cycling']) as sport) as s "
        f"left join ({paired}) as h on h.sport = s.sport and h.b_rank > h.a_rank "
        f"and list_contains(h.b_rules, r.rule_id) "
        f"group by r.rule_id, s.sport order by s.sport, hours desc, r.rule_id",
    )
    return AtlasGold(
        kpis=kpis,
        cities={
            sport: [
                {column: value for column, value in row.items() if column != "sport"}
                for row in cities
                if row["sport"] == sport
            ]
            for sport in SPORTS
        },
        agreement={row["sport"]: row for row in agreement},
        worse_by_rule={
            sport: [
                {"rule_id": row["rule_id"], "hours": row["hours"]}
                for row in worse
                if row["sport"] == sport
            ]
            for sport in SPORTS
        },
    )


def empty_queries(queries: Queries) -> list[str]:
    """One failure for each query that returned no rows."""
    return [
        f"query '{name}' returned no rows: dct renders an empty chart and exits 0"
        for name, rows in queries.items()
        if not rows
    ]


def _differs(what: str, shown: object, gold: object) -> list[str]:
    if shown == gold:
        return []
    return [f"{what}: the board has {shown!r}, gold has {gold!r}"]


def _differs_rows(what: str, shown: Rows, gold: Rows) -> list[str]:
    """Rows compared in order, column by column; the first difference is named."""
    if len(shown) != len(gold):
        return [f"{what}: the board has {len(shown)} rows, gold has {len(gold)}"]
    for index, (board_row, gold_row) in enumerate(zip(shown, gold, strict=True)):
        # A column gold has and the board lacks is a failure even when gold's
        # value is null: `.get` would read the missing column as that null.
        absent = sorted(set(gold_row) - set(board_row))
        if absent:
            return [f"{what}: row {index + 1}: the board has no column {', '.join(absent)}"]
        # The board may carry columns gold has no figure for (a constant label).
        trimmed = {column: board_row[column] for column in gold_row}
        if trimmed != gold_row:
            return [f"{what}: row {index + 1}: the board has {trimmed!r}, gold has {gold_row!r}"]
    return []


def compare_earthquakes(queries: Queries, gold: Gold, *, with_table: bool = True) -> list[str]:
    """Failures of an earthquakes board against `gold`; empty when it is right.

    `with_table` is False for the short board, which draws every query of the
    full one but the table of the largest earthquakes: that query must then be
    absent, and every other is checked the same way.
    """
    failures = empty_queries(queries)
    required = [name for name in EARTHQUAKES_QUERIES if with_table or name != "largest"]
    missing = [name for name in required if name not in queries]
    if not with_table and "largest" in queries:
        failures.append("the short board draws the table of the largest earthquakes")
    if missing:
        return failures + [f"queries missing from the render: {', '.join(missing)}"]
    if gold.events == 0:
        failures.append("gold has no earthquakes in the window: there is nothing to show")
    kpis = queries["kpis"]
    if len(kpis) != 1:
        return failures + [f"kpis: expected one row, the board has {len(kpis)}"]
    kpi, expected = kpis[0], dict(gold.kpis)
    share = expected.pop("reviewed_share")
    failures += _differs_rows("kpis", [kpi], [expected])
    shown = kpi["reviewed_share"]
    if (shown is None) != (share is None) or (
        share is not None and not math.isclose(shown, share, rel_tol=0, abs_tol=SHARE_TOLERANCE)
    ):
        failures.append(f"reviewed share (KPI): the board has {shown!r}, gold has {share!r}")

    per_day: dict[str, int] = {}
    for row in queries["daily"]:
        per_day[row["day"]] = per_day.get(row["day"], 0) + row["events"]
    failures += _differs("earthquakes per UTC day", per_day, dict(gold.events_by_day))
    failures += _differs_rows("daily chart", queries["daily"], gold.daily)
    failures += _differs_rows(
        "by magnitude class", queries["by_magnitude_class"], gold.by_magnitude_class
    )
    failures += _differs_rows("by depth class", queries["by_depth_class"], gold.by_depth_class)
    failures += _differs_rows("top regions", queries["top_regions"], gold.top_regions)
    # The map has no order that means anything; compare by event.
    failures += _differs("map: circles", len(queries["on_map"]), int(gold.kpis["m4_plus"]))
    failures += _differs_rows(
        "map", sorted(queries["on_map"], key=lambda row: row["event_id"]), gold.on_map
    )
    if with_table:
        failures += _differs_rows("table", queries["largest"], gold.largest)
    return failures


def compare_atlas(queries: Queries, gold: AtlasGold) -> list[str]:
    """Failures of the Atlas board against `gold`; empty when it is right."""
    failures = empty_queries(queries)
    missing = [name for name in ATLAS_QUERIES if name not in queries]
    if missing:
        return failures + [f"queries missing from the render: {', '.join(missing)}"]
    if int(gold.kpis["cities_judged"]) == 0:
        failures.append("gold has no verdicts: there is nothing to show")
    kpis = queries["kpis"]
    if len(kpis) != 1:
        return failures + [f"kpis: expected one row, the board has {len(kpis)}"]
    failures += _differs_rows("kpis", kpis, [gold.kpis])
    for sport in SPORTS:
        failures += _differs_rows(f"{sport} cities", queries[f"{sport}_cities"], gold.cities[sport])
        agreement = queries[f"{sport}_agreement"]
        if len(agreement) != 1:
            failures.append(f"{sport} agreement: expected one row, the board has {len(agreement)}")
        else:
            row, counts = agreement[0], gold.agreement.get(sport)
            if counts is None:
                failures.append(f"{sport} agreement: gold has no hours judged by both models")
                continue
            failures += _differs_rows(
                f"{sport} agreement",
                [row],
                [{name: counts[name] for name in counts if name != "sport"}],
            )
            for name, count in (("agree_share", "agree"), ("b_worse_share", "b_worse")):
                expected = counts[count] / counts["hours"]
                if not math.isclose(row[name], expected, rel_tol=0, abs_tol=SHARE_TOLERANCE):
                    failures.append(
                        f"{sport} agreement: {name}: the board has {row[name]!r}, "
                        f"gold has {expected!r}"
                    )
        failures += _differs_rows(
            f"{sport} worse by rule", queries[f"{sport}_worse_by_rule"], gold.worse_by_rule[sport]
        )
    return failures


def check_endurance_atlas(queries: Queries, connection: duckdb.DuckDBPyConnection) -> list[str]:
    return compare_atlas(queries, read_atlas_gold(connection))


def check_earthquakes(queries: Queries, connection: duckdb.DuckDBPyConnection) -> list[str]:
    return compare_earthquakes(queries, read_gold(connection))


def check_earthquakes_short(queries: Queries, connection: duckdb.DuckDBPyConnection) -> list[str]:
    return compare_earthquakes(queries, read_gold(connection), with_table=False)


# One function per board, keyed by the board's id. A board with no entry fails
# the check: a new board brings its own comparison.
BOARD_CHECKS: dict[str, Callable[[Queries, duckdb.DuckDBPyConnection], list[str]]] = {
    "earthquakes": check_earthquakes,
    "earthquakes_short": check_earthquakes_short,
    "endurance_atlas": check_endurance_atlas,
}


def run(paths: Sequence[Path], connection: duckdb.DuckDBPyConnection) -> int:
    """Check every render in `paths`; print the failures; return the exit code."""
    if not paths:
        print("check_boards: no render given", file=sys.stderr)
        return 1
    failed = False
    for path in paths:
        board, queries = load_rendered(path)
        check = BOARD_CHECKS.get(board)
        if check is None:
            failures = [f"no check for board '{board}': add one to BOARD_CHECKS"]
        else:
            try:
                failures = check(queries, connection)
            except KeyError as error:
                # A column the check reads is not in the render: the board changed.
                failures = [f"the render has no column or query {error}"]
        for failure in failures:
            print(f"FAIL {board}: {failure}", file=sys.stderr)
        failed = failed or bool(failures)
        if not failures:
            print(f"OK {board}: every query has rows and every column matches gold")
    return 1 if failed else 0


def main(argv: Sequence[str]) -> int:
    try:
        return run([Path(arg) for arg in argv], attach_lake(read_only=True))
    except CheckError as error:
        print(f"check_boards: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
