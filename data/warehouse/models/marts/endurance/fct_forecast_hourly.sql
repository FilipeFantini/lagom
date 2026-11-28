-- Gold: what the newest forecast says for each city, one row per city and hour
-- (UTC), from the newest issue of that city, with the newest air-quality
-- forecast for the same hour.
--
-- "Newest" is the issue with the largest `issued_at` of the city, not of the
-- table, so a city whose last run failed keeps its own last forecast and a city
-- gets exactly one issue. "Future" is the hour of the issue and after: a forecast
-- starts at midnight UTC of the day it was issued, and the hours before the issue
-- are in the past by then and belong to fct_conditions_hourly. No SQL here reads
-- the clock, so the model gives the same rows whenever it is built.
--
-- Every row joins the city dimension, so no row of this table has a city that is not
-- in it. A city missing from the dimension would lose its rows here, and the
-- reconciliation reconcile_forecast_vs_silver fails on the difference, loudly. The
-- join also makes the dimension a parent, which the job that builds this table builds
-- first, so the table never reads a dimension a job has not made.
--
-- The air-quality forecast reaches 5 days and the weather 7, so the last two
-- days have null air quality, which is expected; `air_quality_fetched_at` is null
-- there too.

with latest as (

    select
        city_id,
        max(issued_at) as issued_at
    from {{ ref('stg_open_meteo__forecast') }}
    group by city_id

)

select
    f.city_id,
    f.valid_at,
    f.issued_at,
    f.temperature_c,
    f.relative_humidity_pct,
    f.dew_point_c,
    f.surface_pressure_hpa,
    f.precipitation_mm,
    f.cloud_cover_pct,
    f.wind_speed_kmh,
    f.wind_direction_deg,
    f.wind_gusts_kmh,
    f.shortwave_radiation_wm2,
    f.direct_radiation_wm2,
    f.diffuse_radiation_wm2,
    f.uv_index,
    f.is_day,
    f.wet_bulb_temperature_c,
    f.vapour_pressure_deficit_kpa,
    f.sunshine_duration_s,
    a.pm10_ugm3,
    a.pm2_5_ugm3,
    a.carbon_monoxide_ugm3,
    a.nitrogen_dioxide_ugm3,
    a.sulphur_dioxide_ugm3,
    a.ozone_ugm3,
    a.dust_ugm3,
    a.uv_index_cams,
    a.us_aqi,
    a.european_aqi,
    a.alder_pollen_grains_m3,
    a.birch_pollen_grains_m3,
    a.grass_pollen_grains_m3,
    a.mugwort_pollen_grains_m3,
    a.olive_pollen_grains_m3,
    a.ragweed_pollen_grains_m3,
    a.fetched_at as air_quality_fetched_at
from {{ ref('stg_open_meteo__forecast') }} as f
inner join latest
    on f.city_id = latest.city_id and f.issued_at = latest.issued_at
inner join {{ ref('dim_endurance_city') }} as c
    on f.city_id = c.city_id
left join {{ ref('stg_open_meteo__air_quality') }} as a
    on f.city_id = a.city_id and f.valid_at = a.valid_at
where f.valid_at >= f.issued_at
