"""The gate on a rendered board: what `dct render` does not fail on.

`dct render` exits 0 when a query returns no rows (a warning only), and it
cannot know whether a number on the page is the one the warehouse holds. This
reads what a render computed (`dct render --format data`) and compares it with
gold in the same lake:

- no query on the board returned zero rows;
- every column of every query the earthquakes board draws, from the headline
  figures to each circle on the map and each row of the table, equals what
  gold holds over the same window;
- the same for every query of the portal's own boards, `index` and `endurance`,
  whose rows also become the sentences and the table of the pages.

Only the rendered rows are compared. Not compared: the constant `usgs_page`
label of the table, the board's static text, and how a chart draws its rows
(the look is reviewed by eye).

Gold is read by queries of this file, written apart from the board's, from
`fct_earthquakes` and, where it has the figure, from the aggregate
`agg_earthquakes_daily_region`: the count of magnitude 4.0 or more, the events
per UTC day and the top regions come from the aggregate, so the board's own path
(the fact table) is checked against a second one.

The portal's boards are checked by the queries of PORTAL_CHECKS, written another way than the
board's where gold allows it: the best and the worst of a city are the smallest of a list of
(share, tie-break, value), not a numbered window; the hours a forecast approved are added up from
what model B said of them; and a share kept is one minus the share lost.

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


PROFILE = "lake.gold.fct_endurance_study_profile"
REDUCTION = "lake.gold.fct_endurance_study_reduction"
VERDICT = "lake.gold.fct_endurance_verdict_hourly"
CITY = "lake.gold.dim_endurance_city"
SHOWN = (
    "('bogota', 'buenos_aires', 'cape_town', 'cairo', 'delhi', 'dubai', 'beijing', 'berlin', "
    "'lagos', 'london', 'madrid', 'mexico_city', 'moscow', 'nairobi', 'new_york_city', "
    "'phoenix', 'reykjavik', 'rio_de_janeiro', 'san_francisco', 'sao_paulo', 'singapore', "
    "'stockholm', 'sydney', 'tokyo')"
)
SHORT = (
    "['San Francisco', 'London', 'Madrid', 'Nairobi', 'São Paulo', 'Cairo', 'Rio de Janeiro', "
    "'Singapore', 'Delhi']"
)
CAUSE_ORDER = "['heat', 'air', 'sun', 'wind', 'rain', 'cold']"

# One row for each city, with the lists its best and worst hour and month are the smallest of.
_CITIES = f"""
    with hourly as (
        select city_id, local_hour as h, sum(b_favourable) / sum(hours) as good,
               sum(b_unfavourable) / sum(hours) as bad
        from {PROFILE} where sport = 'running' group by all having sum(hours) > 0
    ),
    lists as (
        select city_id, max(good) >= 0.05 as has_good_hour,
               if(max(good) >= 0.05, min((-good, bad, h, good)), min((bad, bad, h, good))) as best,
               if(max(good) >= 0.05, min((good, -bad, h)), min((-bad, -bad, h))) as worst
        from hourly group by city_id
    ),
    monthly as (
        select city_id, local_month as m, sum(b_favourable) / sum(hours) as good
        from {PROFILE} where sport = 'running' group by all having sum(hours) > 0
    ),
    months as (
        select city_id, min((-good, m)) as best, min((good, m)) as worst
        from monthly group by city_id
    ),
    held as (
        select city_id, cause, sum(n) as n from (
            unpivot (select * from {PROFILE} where sport = 'running')
            on heat_hours, air_hours, sun_hours, wind_hours, rain_hours, cold_hours
            into name cause value n
        ) group by all having sum(n) > 0
    ),
    main as (
        select city_id, replace(min((-n, cause))[2], '_hours', '') as cause from held group by all
    ),
    days as (
        select city_id,
               sum(b_favourable) filter (sport = 'running')
                   / sum(hours) filter (sport = 'running') as good,
               sum(a_favourable) filter (sport = 'running')
                   / sum(hours) filter (sport = 'running') as forecast,
               sum(b_favourable) filter (sport = 'cycling')
                   / sum(hours) filter (sport = 'cycling') as cycling
        from {PROFILE} group by city_id
    ),
    cities as (
        select c.city_name, c.country_code, round(24.0 * d.good, 1) as good_hours,
               round(24.0 * d.forecast, 1) as forecast_hours,
               round(24.0 * d.cycling, 1) as cycling_hours, l.has_good_hour,
               l.best[3] as best_hour, l.best[4] as best_good_share, l.best[2] as best_bad_share,
               l.worst[3] as worst_hour, -l.worst[2] as worst_bad_share,
               m.best[2] as best_month, round(-24.0 * m.best[1], 1) as best_month_hours,
               m.worst[2] as worst_month, round(24.0 * m.worst[1], 1) as worst_month_hours,
               round(round(-24.0 * m.best[1], 1) - round(24.0 * m.worst[1], 1), 1) as swing,
               main.cause as main_cause, c.city_id
        from {CITY} as c join days as d using (city_id) join lists as l using (city_id)
        join months as m using (city_id) left join main using (city_id)
    )
"""
_CLOCK = f"""
    {_CITIES}
    select c.city_name, h.h as local_hour, h.good as good_share, h.bad as bad_share,
           if(h.h = c.best_hour, if(c.has_good_hour, 'best', 'least_bad'), null) as mark
    from hourly as h join cities as c using (city_id) where c.city_id in {SHOWN}
"""

# The earthquakes of the window, with the strongest beside each. Distances are the angle between two
# points of a sphere by its dot product, where the board uses the haversine formula.
_QUAKES = f"""
    with quakes as (
        select *, exp(ln(10) * 1.5 * magnitude) as e,
               case region when 'CA' then 'California' else region end as area
        from {FCT}
        where date_diff('day', (event_time at time zone 'UTC')::date,
            (select max(event_time at time zone 'UTC')::date from {FCT})) < {WINDOW_DAYS}
    ),
    top as (select * from quakes order by magnitude desc, event_id limit 1),
    ten as (select * from quakes order by magnitude desc, event_id limit 10)
"""

# For each board of the portal, every query it draws or a page reads, written another way.
PORTAL_CHECKS: dict[str, dict[str, str]] = {
    "index": {
        "dots": f"""
            select round(longitude, 1) as longitude, round(latitude, 1) as latitude, magnitude,
                   depth_class
            from {FCT}
            where magnitude >= 2.5 and latitude >= -66 and latitude <= 74
                and date_diff('day', (event_time at time zone 'UTC')::date,
                    (select max(event_time at time zone 'UTC')::date from {FCT})) < {WINDOW_DAYS}
            order by magnitude desc, event_id
        """,
        "earthquakes": f"""
            with recent as (
                select * from {FCT}
                where date_diff('day', (event_time at time zone 'UTC')::date,
                    (select max(event_time at time zone 'UTC')::date from {FCT})) < {WINDOW_DAYS}
            )
            select count(event_id) as events, max(magnitude) as largest,
                   min((-magnitude, event_id, place))[3] as largest_place,
                   count(*) filter (magnitude >= 2.5 and latitude >= -66 and latitude <= 74)
                       as drawn
            from recent
        """,
    },
    "seismic": {
        "headline": f"""
            {_QUAKES},
            parts as (
                select round(100 * (select e from top) / sum(e))::int as one,
                       round(100 * ((select sum(e) from ten) - (select e from top)) / sum(e))::int
                           as nine
                from quakes
            )
            select (select count(event_id) from quakes) as events, one, nine,
                   100 - (one + nine) as others, top.magnitude as largest,
                   top.place as largest_place,
                   strftime(timezone('UTC', top.event_time), '%-d %B, %H:%M') as largest_at,
                   (select count(*) from quakes where not magnitude < 4) as four_or_more,
                   (select count(*) from quakes where not magnitude < 6) as six_or_more,
                   (select count(*) from quakes where not magnitude >= 2.5) as small,
                   (select count(*) from quakes where depth_km > 300) as deep,
                   (select strftime(timezone('UTC', event_time), '%-d %B') from quakes
                    order by event_time limit 1) as first_day,
                   (select strftime(timezone('UTC', event_time), '%-d %B %Y') from quakes
                    order by event_time desc limit 1) as last_day
            from parts, top
        """,
        "deepest": f"""
            {_QUAKES}
            select round(max(depth_km))::int as depth_km,
                   min((-depth_km, event_id, place))[3] as place,
                   min((-depth_km, event_id, magnitude))[3] as magnitude
            from quakes
        """,
        "dots": f"""
            {_QUAKES}
            select round(longitude, 1) as longitude, round(latitude, 1) as latitude,
                   if(depth_km < 0, 0, round(depth_km))::int as depth_km, magnitude, depth_class,
                   ifnull(place, 'Place not given') as place,
                   strftime(timezone('UTC', event_time), '%-d %b, %H:%M UTC') as happened
            from quakes where magnitude >= 2.5 and latitude >= -66 and latitude <= 74
            order by magnitude desc, event_id
        """,
        "sizes": f"""
            {_QUAKES},
            bands (low, high, size) as (values
                (-99, 1, 'under 1'), (1, 2, '1 to 2'), (2, 3, '2 to 3'), (3, 4, '3 to 4'),
                (4, 5, '4 to 5'), (5, 6, '5 to 6'), (6, 7, '6 to 7'), (7, 99, '7 or more'))
            select size, count(*) as events
            from bands join quakes on magnitude >= low and magnitude < high
            group by size, low order by low desc
        """,
        "most_felt": f"""
            {_QUAKES}
            select magnitude, ifnull(place, 'Place not given') as place, felt_reports,
                   event_id = (select event_id from top) as is_strongest,
                   format('Magnitude {{:.1f}}, {{}}', magnitude, ifnull(place, 'place not given'))
                       as label
            from quakes where ifnull(felt_reports, 0) > 0
            order by felt_reports desc, event_id limit 8
        """,
        "heard_in": f"""
            {_QUAKES}
            select ifnull(area, 'Place not given') as region, count(*) as events,
                   count(*) / (select count(*) from quakes where magnitude < 2.5) as share
            from quakes where magnitude < 2.5 group by area
            order by events desc, region limit 12
        """,
        "after": f"""
            {_QUAKES},
            later as (
                select (epoch(q.event_time) - epoch(top.event_time)) / 86400 as days,
                       q.event_id <> top.event_id and 6371 * acos(least(1, greatest(-1,
                           sin(radians(q.latitude)) * sin(radians(top.latitude))
                           + cos(radians(q.latitude)) * cos(radians(top.latitude))
                               * cos(radians(q.longitude) - radians(top.longitude))))) <= 200
                           as near
                from quakes as q, top where q.event_time >= top.event_time
            )
            select n::int as day,
                   (select count(*) from later where near and days >= n - 1 and days < n) as events
            from range(1, 15) as t (n)
            where n = 1 or n <= (select max(days) from later)
            order by n
        """,
        "largest": f"""
            {_QUAKES}
            select strftime(timezone('UTC', event_time), '%-d %b, %H:%M') as happened, magnitude,
                   ifnull(place, 'Place not given') as place, round(depth_km)::int as depth_km,
                   ifnull(felt_reports, 0) as felt_reports, url
            from quakes order by magnitude desc, event_id limit 30
        """,
    },
    "endurance": {
        "headline": f"""
            with added as (
                select sum(b_favourable + a_favourable_b_caution + a_favourable_b_unfavourable)
                           as approved,
                       sum(a_favourable_b_caution) as c, sum(a_favourable_b_unfavourable) as b,
                       (select count(*) from (select distinct city_id from {PROFILE})) as cities,
                       min(window_from) as f, max(window_to) as t
                from {PROFILE} where sport = 'running'
            )
            select 100 - round(100.0 * c / approved)::int
                       - round(100.0 * b / approved)::int as good,
                   round(100.0 * c / approved)::int as caution,
                   round(100.0 * b / approved)::int as bad,
                   round(100.0 * c / approved)::int + round(100.0 * b / approved)::int as left_out,
                   cities, strftime(f at time zone 'UTC', '%-d %B %Y') as first_day,
                   strftime(t at time zone 'UTC', '%-d %B %Y') as last_day
            from added
        """,
        "cities": f"{_CITIES} select * from cities order by city_name, city_id",
        "promise": f"""
            {_CITIES} select city_name, forecast_hours, good_hours from cities
            where city_id in {SHOWN} order by good_hours desc, city_name
        """,
        "clock": f"{_CLOCK} order by c.good_hours desc, c.city_name, h.h",
        "clock_short": f"""
            select * from ({_CLOCK}) where list_contains({SHORT}, city_name)
            order by list_position({SHORT}, city_name), local_hour
        """,
        "months": f"""
            {_CITIES} select c.city_name, m.m as local_month, round(24.0 * m.good, 1) as good_hours
            from monthly as m join cities as c using (city_id) where c.city_id in {SHOWN}
            order by c.good_hours desc, c.city_name, m.m
        """,
        "causes_drawn": f"""
            {_CITIES}
            select c.city_name, replace(h.cause, '_hours', '') as cause,
                   h.n / (select sum(n) from held where city_id = h.city_id) as share
            from held as h join cities as c using (city_id) where c.city_id in {SHOWN}
            order by c.good_hours desc, c.city_name,
                     list_position({CAUSE_ORDER}, replace(h.cause, '_hours', ''))
        """,
        "hardest": f"""
            {_CITIES} select city_name, worst_bad_share, best_bad_share, best_hour from cities
            order by good_hours, best_bad_share desc, city_name limit 18
        """,
        "next_hours": f"""
            with t as (select epoch(issued_at)::bigint as at from {VERDICT}
                       order by issued_at desc limit 1)
            select c.city_name, (epoch(v.valid_at)::bigint - t.at) // 3600 as step,
                   epoch(v.valid_at)::bigint as at,
                   strftime(timezone('UTC', v.valid_at), '%-d %b %H:%M') as utc,
                   strftime(timezone(c.timezone, v.valid_at), '%a %-I %p') as local_time,
                   coalesce(map {{'favourable': 'good', 'caution': 'caution',
                                 'unfavourable': 'bad'}}[v.level], 'unknown') as level,
                   coalesce((
                       select string_agg(distinct word, ', ' order by word) from (
                           select coalesce(map {{'uv': 'sun', 'gust': 'wind'}}[w], w) as word
                           from (select split_part(unnest(v.deciding_rules), '_', 1) as w)
                       )
                   ), '') as reasons
            from {VERDICT} as v join {CITY} as c using (city_id) cross join t
            where v.model = 'B' and v.sport = 'running' and v.city_id in {SHOWN}
                and epoch(v.valid_at) between t.at and t.at + 47 * 3600
            order by c.city_name, v.valid_at
        """,
        "issue": f"""
            select strftime(issued_at at time zone 'UTC', '%-d %B, %H:%M') as newest
            from {VERDICT} order by issued_at desc limit 1
        """,
        "reduction": f"""
            select components, any_value(variance_kept) as variance_kept,
                   1 - sum(hours - same_level) / sum(hours) as same_share
            from {REDUCTION} group by components order by components
        """,
        "reduction_at_95": f"""
            with k as (select * from {REDUCTION} where hours > 0 and components = (
                select arg_min(components, components) from {REDUCTION} where variance_kept >= 0.95
            ))
            select min(components) as components, min(variance_kept) as variance_kept,
                   1 - sum(hours - same_level) / sum(hours) as same_share,
                   min((same_level / hours, city_name))[2] as lowest_city,
                   min((same_level / hours, city_name))[1] as lowest_share,
                   min((-same_level / hours, city_name))[2] as highest_city,
                   -min((-same_level / hours, city_name))[1] as highest_share
            from k join {CITY} using (city_id)
        """,
    },
}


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


def _same(shown: object, gold: object) -> bool:
    if isinstance(shown, float) or isinstance(gold, float):
        return (
            isinstance(shown, int | float)
            and isinstance(gold, int | float)
            and math.isclose(shown, gold, rel_tol=0, abs_tol=SHARE_TOLERANCE)
        )
    return shown == gold


def compare_portal(queries: Queries, gold: Queries) -> list[str]:
    """Failures of a portal board: every query it renders, in order, column by column."""
    failures = empty_queries(queries)
    if set(queries) != set(gold):
        return failures + [
            f"the board draws {sorted(queries)}, the check knows {sorted(gold)}: change both"
        ]
    for name, expected in gold.items():
        shown = queries[name]
        if len(shown) != len(expected):
            failures.append(f"{name}: the board has {len(shown)} rows, gold has {len(expected)}")
            continue
        for index, (board_row, gold_row) in enumerate(zip(shown, expected, strict=True)):
            wrong = sorted(
                column
                for column in set(board_row) | set(gold_row)
                if column not in board_row
                or column not in gold_row
                or not _same(board_row[column], gold_row[column])
            )
            if wrong:
                failures.append(
                    f"{name}: row {index + 1}, {', '.join(wrong)}: the board has {board_row!r}, "
                    f"gold has {gold_row!r}"
                )
                break
    return failures


def check_portal(board: str) -> Callable[[Queries, duckdb.DuckDBPyConnection], list[str]]:
    def check(queries: Queries, connection: duckdb.DuckDBPyConnection) -> list[str]:
        gold = {name: _rows(connection, sql) for name, sql in PORTAL_CHECKS[board].items()}
        return compare_portal(queries, gold)

    return check


def check_earthquakes(queries: Queries, connection: duckdb.DuckDBPyConnection) -> list[str]:
    return compare_earthquakes(queries, read_gold(connection))


def check_earthquakes_short(queries: Queries, connection: duckdb.DuckDBPyConnection) -> list[str]:
    return compare_earthquakes(queries, read_gold(connection), with_table=False)


# One function per board, keyed by the board's id. A board with no entry fails
# the check: a new board brings its own comparison.
BOARD_CHECKS: dict[str, Callable[[Queries, duckdb.DuckDBPyConnection], list[str]]] = {
    "earthquakes": check_earthquakes,
    "earthquakes_short": check_earthquakes_short,
    "index": check_portal("index"),
    "seismic": check_portal("seismic"),
    "endurance": check_portal("endurance"),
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
