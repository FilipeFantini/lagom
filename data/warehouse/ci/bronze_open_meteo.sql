-- Small stand-ins for the Open-Meteo tables of bronze, for the dbt build in CI.
-- Same names, columns and types as dlt writes them (only the ones silver reads).
-- Hand-made rows, no real data. Two cities, a few hours:
--   madrid  in Europe: pollen is a number (zero out of season)
--   delhi   outside Europe: every pollen column is null, as the API gives it
-- What they exercise:
--   previous_runs   hours 00:00 to 02:00 of 2026-11-20 at lead 0 (17 variables) and
--                   lead 1 (the five core variables; the other twelve are null)
--   air_quality     the same three hours, and the forecast hours 12:00 and 13:00 of
--                   2026-11-28; 14:00 has none, as the last days of a forecast
--   forecast        two issues of each city (10:00 and 12:00 on 2026-11-28), the
--                   older with an hour before its own issue (09:00); gold serves
--                   the newer, from its hour on
--   era5            the three history hours, without a UV index
--   boundary        hour 02:00 of the history, in both cities: humidity and cloud
--                   cover at 100, precipitation, wind speed and gusts and the
--                   PM10 and PM2.5 at 0, the hard limits the gold tests enforce
create schema if not exists bronze;

create or replace table bronze.open_meteo_cities (
    city_id varchar,
    name varchar,
    country_code varchar,
    continent varchar,
    latitude double,
    longitude double,
    elevation_m bigint,
    timezone varchar,
    population bigint,
    koppen_class varchar,
    in_staging boolean,
    selection_note varchar
);

insert into bronze.open_meteo_cities values
    ('madrid', 'Madrid', 'ES', 'Europe', 40.4165, -3.70256, 667, 'Europe/Madrid', 3223334, 'BSk', true,
        'Mediterranean plateau, pollen'),
    ('delhi', 'Delhi', 'IN', 'Asia', 28.65195, 77.23149, 227, 'Asia/Kolkata', 10927986, 'BSh', true,
        'Polluted subtropical megacity');

create or replace table bronze.open_meteo_previous_runs (
    city_id varchar,
    valid_at timestamp with time zone,
    lead_day bigint,
    temperature_2m double,
    relative_humidity_2m double,
    dew_point_2m double,
    surface_pressure double,
    precipitation double,
    cloud_cover double,
    wind_speed_10m double,
    wind_direction_10m double,
    wind_gusts_10m double,
    shortwave_radiation double,
    direct_radiation double,
    diffuse_radiation double,
    uv_index double,
    is_day double,
    wet_bulb_temperature_2m double,
    vapour_pressure_deficit double,
    sunshine_duration double
);

insert into bronze.open_meteo_previous_runs values
    ('madrid', '2026-11-20 00:00:00+00', 0, 14.0, 60.0, 6.0, 1013.0, 0.0, 25.0, 8.0, 180.0, 15.0, 0.0, 0.0, 0.0, 0.0, 0.0, 10.0, 0.8, 0.0),
    ('madrid', '2026-11-20 00:00:00+00', 1, 15.0, 60.0, null, null, 0.0, null, 8.0, null, 15.0, null, null, null, null, null, null, null, null),
    ('madrid', '2026-11-20 01:00:00+00', 0, 14.5, 59.0, 6.0, 1013.0, 0.0, 25.0, 9.0, 180.0, 16.0, 100.0, 60.0, 40.0, 0.5, 1.0, 10.0, 0.8, 1200.0),
    ('madrid', '2026-11-20 01:00:00+00', 1, 15.5, 59.0, null, null, 0.0, null, 9.0, null, 16.0, null, null, null, null, null, null, null, null),
    ('madrid', '2026-11-20 02:00:00+00', 0, 15.0, 100.0, 6.0, 1013.0, 0.0, 100.0, 0.0, 180.0, 0.0, 200.0, 120.0, 80.0, 1.0, 1.0, 10.0, 0.8, 2400.0),
    ('madrid', '2026-11-20 02:00:00+00', 1, 16.0, 100.0, null, null, 0.0, null, 0.0, null, 0.0, null, null, null, null, null, null, null, null),
    ('delhi', '2026-11-20 00:00:00+00', 0, 24.0, 60.0, 16.0, 1013.0, 0.0, 25.0, 8.0, 180.0, 15.0, 0.0, 0.0, 0.0, 0.0, 0.0, 20.0, 0.8, 0.0),
    ('delhi', '2026-11-20 00:00:00+00', 1, 25.0, 60.0, null, null, 0.0, null, 8.0, null, 15.0, null, null, null, null, null, null, null, null),
    ('delhi', '2026-11-20 01:00:00+00', 0, 24.5, 59.0, 16.0, 1013.0, 0.0, 25.0, 9.0, 180.0, 16.0, 100.0, 60.0, 40.0, 0.5, 1.0, 20.0, 0.8, 1200.0),
    ('delhi', '2026-11-20 01:00:00+00', 1, 25.5, 59.0, null, null, 0.0, null, 9.0, null, 16.0, null, null, null, null, null, null, null, null),
    ('delhi', '2026-11-20 02:00:00+00', 0, 25.0, 100.0, 16.0, 1013.0, 0.0, 100.0, 0.0, 180.0, 0.0, 200.0, 120.0, 80.0, 1.0, 1.0, 20.0, 0.8, 2400.0),
    ('delhi', '2026-11-20 02:00:00+00', 1, 26.0, 100.0, null, null, 0.0, null, 0.0, null, 0.0, null, null, null, null, null, null, null, null);

-- dlt writes the id of the load that last wrote each row, as text with a varying number of
-- decimals.
alter table bronze.open_meteo_previous_runs add column _dlt_load_id varchar;
update bronze.open_meteo_previous_runs set _dlt_load_id = '1764300000.123456';

create or replace table bronze.open_meteo_era5 (
    city_id varchar,
    valid_at timestamp with time zone,
    temperature_2m double,
    relative_humidity_2m double,
    dew_point_2m double,
    surface_pressure double,
    precipitation double,
    cloud_cover double,
    wind_speed_10m double,
    wind_direction_10m double,
    wind_gusts_10m double,
    shortwave_radiation double,
    direct_radiation double,
    diffuse_radiation double,
    is_day double,
    wet_bulb_temperature_2m double,
    vapour_pressure_deficit double,
    sunshine_duration double
);

insert into bronze.open_meteo_era5 values
    ('madrid', '2026-11-20 00:00:00+00', 13.7, 60.0, 5.699999999999999, 1013.0, 0.0, 25.0, 8.0, 180.0, 15.0, 0.0, 0.0, 0.0, 0.0, 9.7, 0.8, 0.0),
    ('madrid', '2026-11-20 01:00:00+00', 14.2, 59.0, 5.699999999999999, 1013.0, 0.0, 25.0, 9.0, 180.0, 16.0, 100.0, 60.0, 40.0, 1.0, 9.7, 0.8, 1200.0),
    ('madrid', '2026-11-20 02:00:00+00', 14.7, 100.0, 5.699999999999999, 1013.0, 0.0, 100.0, 0.0, 180.0, 0.0, 200.0, 120.0, 80.0, 1.0, 9.7, 0.8, 2400.0),
    ('delhi', '2026-11-20 00:00:00+00', 23.7, 60.0, 15.7, 1013.0, 0.0, 25.0, 8.0, 180.0, 15.0, 0.0, 0.0, 0.0, 0.0, 19.7, 0.8, 0.0),
    ('delhi', '2026-11-20 01:00:00+00', 24.2, 59.0, 15.7, 1013.0, 0.0, 25.0, 9.0, 180.0, 16.0, 100.0, 60.0, 40.0, 1.0, 19.7, 0.8, 1200.0),
    ('delhi', '2026-11-20 02:00:00+00', 24.7, 100.0, 15.7, 1013.0, 0.0, 100.0, 0.0, 180.0, 0.0, 200.0, 120.0, 80.0, 1.0, 19.7, 0.8, 2400.0);

create or replace table bronze.open_meteo_air_quality (
    city_id varchar,
    valid_at timestamp with time zone,
    fetched_at timestamp with time zone,
    pm10 double,
    pm2_5 double,
    carbon_monoxide double,
    nitrogen_dioxide double,
    sulphur_dioxide double,
    ozone double,
    dust double,
    uv_index double,
    us_aqi double,
    european_aqi double,
    alder_pollen double,
    birch_pollen double,
    grass_pollen double,
    mugwort_pollen double,
    olive_pollen double,
    ragweed_pollen double
);

insert into bronze.open_meteo_air_quality values
    ('madrid', '2026-11-20 00:00:00+00', '2026-11-21 00:30:00+00', 30.0, 15.0, 220.0, 18.0, 4.0, 55.0, 2.0, 0.0, 55.0, 38.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    ('madrid', '2026-11-20 01:00:00+00', '2026-11-21 00:30:00+00', 31.0, 16.0, 220.0, 18.0, 4.0, 55.0, 2.0, 0.4, 55.0, 38.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    ('madrid', '2026-11-20 02:00:00+00', '2026-11-21 00:30:00+00', 0.0, 0.0, 220.0, 18.0, 4.0, 55.0, 2.0, 0.8, 55.0, 38.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    ('madrid', '2026-11-28 12:00:00+00', '2026-11-28 10:30:00+00', 32.0, 17.0, 220.0, 18.0, 4.0, 55.0, 2.0, 0.8, 55.0, 38.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    ('madrid', '2026-11-28 13:00:00+00', '2026-11-28 10:30:00+00', 33.0, 18.0, 220.0, 18.0, 4.0, 55.0, 2.0, 1.2000000000000002, 55.0, 38.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    ('delhi', '2026-11-20 00:00:00+00', '2026-11-21 00:30:00+00', 30.0, 15.0, 220.0, 18.0, 4.0, 55.0, 2.0, 0.0, 55.0, 38.0, null, null, null, null, null, null),
    ('delhi', '2026-11-20 01:00:00+00', '2026-11-21 00:30:00+00', 31.0, 16.0, 220.0, 18.0, 4.0, 55.0, 2.0, 0.4, 55.0, 38.0, null, null, null, null, null, null),
    ('delhi', '2026-11-20 02:00:00+00', '2026-11-21 00:30:00+00', 0.0, 0.0, 220.0, 18.0, 4.0, 55.0, 2.0, 0.8, 55.0, 38.0, null, null, null, null, null, null),
    ('delhi', '2026-11-28 12:00:00+00', '2026-11-28 10:30:00+00', 32.0, 17.0, 220.0, 18.0, 4.0, 55.0, 2.0, 0.8, 55.0, 38.0, null, null, null, null, null, null),
    ('delhi', '2026-11-28 13:00:00+00', '2026-11-28 10:30:00+00', 33.0, 18.0, 220.0, 18.0, 4.0, 55.0, 2.0, 1.2000000000000002, 55.0, 38.0, null, null, null, null, null, null);

-- The air quality the endurance verdicts read (ADR-0058): the 12 hours before the newest
-- forecast issue (the US AQI's NowCast looks back that far) and the hours after it up to
-- 2026-11-30 06:00, so the last forecast hours have none, as the last days of a real forecast.
-- Delhi's PM2.5 is 80 from 00:00 to 11:00 on 2026-11-29: unfavourable by air quality.
-- The two hours of 2026-11-28 above are not repeated.
insert into bronze.open_meteo_air_quality
with hours as (
    select ts::timestamp at time zone 'UTC' as valid_at, hour(ts) as h
    from generate_series(timestamp '2026-11-28 00:00:00', timestamp '2026-11-30 06:00:00', interval 1 hour) as t (ts)
    where ts not in (timestamp '2026-11-28 12:00:00', timestamp '2026-11-28 13:00:00')
),
cities as (
    select * from (values ('madrid'), ('delhi')) as c (city_id)
)
select
    city_id, valid_at, timestamptz '2026-11-28 10:30:00+00',
    30.0,
    case
        when city_id = 'delhi' and valid_at >= timestamptz '2026-11-29 00:00:00+00'
            and valid_at < timestamptz '2026-11-29 12:00:00+00' then 80.0
        else 15.0 + h % 4
    end,
    220.0, 18.0, 4.0, 55.0, 2.0, 0.5, 55.0, 38.0,
    case when city_id = 'madrid' then 0.0 end, case when city_id = 'madrid' then 0.0 end,
    case when city_id = 'madrid' then 0.0 end, case when city_id = 'madrid' then 0.0 end,
    case when city_id = 'madrid' then 0.0 end, case when city_id = 'madrid' then 0.0 end
from hours cross join cities;

-- dlt writes the id of the load that last wrote each row, as text with a varying number of
-- decimals.
alter table bronze.open_meteo_air_quality add column _dlt_load_id varchar;
update bronze.open_meteo_air_quality set _dlt_load_id = '1764300001.5';

create or replace table bronze.open_meteo_forecast (
    city_id varchar,
    valid_at timestamp with time zone,
    issued_at timestamp with time zone,
    temperature_2m double,
    relative_humidity_2m double,
    dew_point_2m double,
    surface_pressure double,
    precipitation double,
    cloud_cover double,
    wind_speed_10m double,
    wind_direction_10m double,
    wind_gusts_10m double,
    shortwave_radiation double,
    direct_radiation double,
    diffuse_radiation double,
    uv_index double,
    is_day double,
    wet_bulb_temperature_2m double,
    vapour_pressure_deficit double,
    sunshine_duration double
);

insert into bronze.open_meteo_forecast values
    ('madrid', '2026-11-28 09:00:00+00', '2026-11-28 10:00:00+00', 15.5, 57.0, 6.0, 1013.0, 0.0, 25.0, 11.0, 180.0, 18.0, 300.0, 180.0, 120.0, 1.5, 1.0, 10.0, 0.8, 3600.0),
    ('madrid', '2026-11-28 10:00:00+00', '2026-11-28 10:00:00+00', 16.0, 56.0, 6.0, 1013.0, 0.0, 25.0, 12.0, 180.0, 19.0, 400.0, 240.0, 160.0, 2.0, 1.0, 10.0, 0.8, 4800.0),
    ('madrid', '2026-11-28 11:00:00+00', '2026-11-28 10:00:00+00', 16.5, 55.0, 6.0, 1013.0, 0.0, 25.0, 13.0, 180.0, 20.0, 500.0, 300.0, 200.0, 2.5, 1.0, 10.0, 0.8, 6000.0),
    ('madrid', '2026-11-28 12:00:00+00', '2026-11-28 10:00:00+00', 14.0, 60.0, 6.0, 1013.0, 0.0, 25.0, 8.0, 180.0, 15.0, 0.0, 0.0, 0.0, 0.0, 1.0, 10.0, 0.8, 0.0),
    ('madrid', '2026-11-28 11:00:00+00', '2026-11-28 12:00:00+00', 17.5, 55.0, 7.0, 1013.0, 0.0, 25.0, 13.0, 180.0, 20.0, 500.0, 300.0, 200.0, 2.5, 1.0, 11.0, 0.8, 6000.0),
    ('madrid', '2026-11-28 12:00:00+00', '2026-11-28 12:00:00+00', 15.0, 60.0, 7.0, 1013.0, 0.0, 25.0, 8.0, 180.0, 15.0, 0.0, 0.0, 0.0, 0.0, 1.0, 11.0, 0.8, 0.0),
    ('madrid', '2026-11-28 13:00:00+00', '2026-11-28 12:00:00+00', 15.5, 59.0, 7.0, 1013.0, 0.0, 25.0, 9.0, 180.0, 16.0, 100.0, 60.0, 40.0, 0.5, 1.0, 11.0, 0.8, 1200.0),
    ('madrid', '2026-11-28 14:00:00+00', '2026-11-28 12:00:00+00', 16.0, 58.0, 7.0, 1013.0, 0.0, 25.0, 10.0, 180.0, 17.0, 200.0, 120.0, 80.0, 1.0, 1.0, 11.0, 0.8, 2400.0),
    ('delhi', '2026-11-28 09:00:00+00', '2026-11-28 10:00:00+00', 25.5, 57.0, 16.0, 1013.0, 0.0, 25.0, 11.0, 180.0, 18.0, 300.0, 180.0, 120.0, 1.5, 1.0, 20.0, 0.8, 3600.0),
    ('delhi', '2026-11-28 10:00:00+00', '2026-11-28 10:00:00+00', 26.0, 56.0, 16.0, 1013.0, 0.0, 25.0, 12.0, 180.0, 19.0, 400.0, 240.0, 160.0, 2.0, 1.0, 20.0, 0.8, 4800.0),
    ('delhi', '2026-11-28 11:00:00+00', '2026-11-28 10:00:00+00', 26.5, 55.0, 16.0, 1013.0, 0.0, 25.0, 13.0, 180.0, 20.0, 500.0, 300.0, 200.0, 2.5, 1.0, 20.0, 0.8, 6000.0),
    ('delhi', '2026-11-28 12:00:00+00', '2026-11-28 10:00:00+00', 24.0, 60.0, 16.0, 1013.0, 0.0, 25.0, 8.0, 180.0, 15.0, 0.0, 0.0, 0.0, 0.0, 1.0, 20.0, 0.8, 0.0),
    ('delhi', '2026-11-28 11:00:00+00', '2026-11-28 12:00:00+00', 27.5, 55.0, 17.0, 1013.0, 0.0, 25.0, 13.0, 180.0, 20.0, 500.0, 300.0, 200.0, 2.5, 1.0, 21.0, 0.8, 6000.0),
    ('delhi', '2026-11-28 12:00:00+00', '2026-11-28 12:00:00+00', 25.0, 60.0, 17.0, 1013.0, 0.0, 25.0, 8.0, 180.0, 15.0, 0.0, 0.0, 0.0, 0.0, 1.0, 21.0, 0.8, 0.0),
    ('delhi', '2026-11-28 13:00:00+00', '2026-11-28 12:00:00+00', 25.5, 59.0, 17.0, 1013.0, 0.0, 25.0, 9.0, 180.0, 16.0, 100.0, 60.0, 40.0, 0.5, 1.0, 21.0, 0.8, 1200.0),
    ('delhi', '2026-11-28 14:00:00+00', '2026-11-28 12:00:00+00', 26.0, 58.0, 17.0, 1013.0, 0.0, 25.0, 10.0, 180.0, 17.0, 200.0, 120.0, 80.0, 1.0, 1.0, 21.0, 0.8, 2400.0);

-- The rest of the newest issue (2026-11-28 12:00), up to 2026-11-30 12:00: 49 hours in all, so
-- the Atlas's 24-hour and 48-hour windows differ and the 49th hour is outside both. Plain
-- arithmetic, no sin(): a result must not depend on the platform's libm.
--   madrid  mild (8 to 16 C), favourable, but: wind 45 km/h with gusts of 62 on 2026-11-29
--           06:00 to 09:00 (unfavourable for both sports), wind 25 at 12:00 (caution), gusts of
--           45 with a mean of 15 at 15:00 and 16:00 (caution for cycling only), 3 mm of rain at
--           20:00 and 21:00 (caution), 9 mm at 03:00 on 2026-11-30 (unfavourable), and a UV
--           index of 8.5 at 12:00 and 13:00 (caution, a rule model A lacks)
--   delhi   15 C at night to 33 C at 08:00 UTC: caution by heat in the day, unfavourable at
--           the peak (WBGT above 26.5), favourable at night; model A has no heat rule
insert into bronze.open_meteo_forecast
with hours as (
    select ts::timestamp at time zone 'UTC' as valid_at, hour(ts) as h, cast(ts as date) as d
    from generate_series(timestamp '2026-11-28 15:00:00', timestamp '2026-11-30 12:00:00', interval 1 hour) as t (ts)
),
cities as (
    select * from (values ('madrid'), ('delhi')) as c (city_id)
),
weather as (
    select
        city_id, valid_at, h, d,
        case
            when city_id = 'madrid' then 8.0 + greatest(0, 8 - abs(h - 14))
            else 15.0 + greatest(0, 18 - abs(h - 8) * 2)
        end as temperature,
        case when city_id = 'madrid' then 55.0 else 50.0 end as humidity,
        case when city_id = 'madrid' then 6.0 else 16.0 end as dew_point,
        case
            when city_id = 'madrid' and d = date '2026-11-29' and h between 6 and 9 then 45.0
            when city_id = 'madrid' and d = date '2026-11-29' and h = 12 then 25.0
            when city_id = 'madrid' and d = date '2026-11-29' and h in (15, 16) then 15.0
            else 6.0 + h % 5
        end as wind,
        case when city_id = 'madrid' then 400.0 - abs(h - 12) * 60 else 800.0 - abs(h - 6) * 150 end as radiation
    from hours cross join cities
)
select
    city_id, valid_at, timestamptz '2026-11-28 12:00:00+00',
    temperature, humidity, dew_point, 1013.0,
    case
        when city_id = 'madrid' and d = date '2026-11-29' and h in (20, 21) then 3.0
        when city_id = 'madrid' and d = date '2026-11-30' and h = 3 then 9.0
        else 0.0
    end,
    25.0, wind, 180.0,
    case
        when city_id = 'madrid' and d = date '2026-11-29' and h between 6 and 9 then 62.0
        when city_id = 'madrid' and d = date '2026-11-29' and h in (15, 16) then 45.0
        else wind + 8.0
    end,
    greatest(0.0, radiation), greatest(0.0, radiation) * 0.6, greatest(0.0, radiation) * 0.4,
    case
        when city_id = 'madrid' and h in (12, 13) and d = date '2026-11-29' then 8.5
        else greatest(0.0, 5.0 - abs(h - 12))
    end,
    case when radiation > 0 then 1.0 else 0.0 end,
    temperature - 6.0, 0.8, greatest(0.0, radiation) * 8.0
from weather;
