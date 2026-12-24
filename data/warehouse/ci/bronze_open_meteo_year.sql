-- A year of history for the endurance study (ADR-0065): the first three days of each month from
-- 2025-12 to 2026-11, for the two cities of bronze_open_meteo.sql. Hand-made formulas, no real
-- data and nothing random: a day and a season that rise and fall, with a different phase for each
-- variable so that no two are the same curve.
--   delhi   hot from April to September and polluted from November to February
--   madrid  mild, with rain on the second day of each month and wind on the third
-- The three days are consecutive, as the US AQI's windows need.

create or replace temp table study_year as
with hours as (
    select
        c.city_id,
        ts at time zone 'UTC' as valid_at,
        day(ts) as d,
        hour(ts) as h,
        greatest(0, sin((hour(ts) + c.sun_shift - 6) / 12.0 * pi())) as sun,
        -cos((month(ts) - 1) / 12.0 * 2 * pi()) as season
    from (values ('madrid', 0), ('delhi', 5)) as c (city_id, sun_shift)
    cross join (
        select unnest(generate_series(m, m + interval 71 hour, interval 1 hour)) as ts
        from generate_series(timestamp '2025-12-01', timestamp '2026-11-01', interval 1 month) as t (m)
    )
)

select
    *,
    case when city_id = 'delhi' then 24 + 8 * season else 13 + 8 * season end + 7 * sun as temperature,
    case when city_id = 'madrid' and d = 3 then 26 else 7 + h % 5 end::double as wind,
    case when city_id = 'madrid' and d = 2 and h % 6 = 0 then 3 + h / 6.0 else 0 end::double as rain,
    case when city_id = 'delhi' then 45 - 35 * season else 9 + d end + h % 7 as pm
from hours;

insert into bronze.open_meteo_previous_runs
select
    city_id, valid_at,
    temperature, 65 - 20 * sun + 3 * d, temperature - 8, 1000 + 6 * cos(h) + d, rain,
    20.0 * d, wind, 180.0, wind * 1.6 + h % 3,
    800 * sun, 560 * sun * (0.6 + 0.1 * d), 240 * sun, (6 + 3 * season) * sun,
    (sun > 0)::int::double, temperature - 4, 0.8 + sun, 3600 * (sun > 0)::int,
    '1764300000.123456'
from study_year;

insert into bronze.open_meteo_air_quality
select
    city_id, valid_at, valid_at,
    pm * 1.7 + h % 4, pm, 200 + 4 * pm + h, 15 + pm / 3 + h % 5, 4 + pm / 10 + h % 3,
    50 + 40 * sun + d, 2.0, (6 + 3 * season) * sun, 55.0, 38.0,
    case when city_id = 'madrid' then 0.0 end, case when city_id = 'madrid' then 0.0 end,
    case when city_id = 'madrid' then 0.0 end, case when city_id = 'madrid' then 0.0 end,
    case when city_id = 'madrid' then 0.0 end, case when city_id = 'madrid' then 0.0 end,
    '1764300001.5'
from study_year;

drop table study_year;
