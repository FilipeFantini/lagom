-- Gold: the conditions each city had, one row per city and hour (UTC): the
-- weather model's own value for the hour (Previous Runs, lead 0, the 17
-- variables) with the air quality for the same hour.
--
-- Every hour with a weather value is kept. The air quality is joined on, so an
-- hour the air-quality pipeline has not loaded keeps its weather and has null air
-- quality; `is_complete` says which rows have everything. Pollen is null outside
-- Europe, which is expected and does not make a row incomplete, so `is_complete`
-- looks at the 17 weather variables, the air-quality row, and its ten variables
-- that are not pollen. A row is flagged, never dropped or filled in.
--
-- Leads 1 to 7 stay in silver: they are forecasts, not what the hour was.
--
-- Every row joins the city dimension, so no row of this table has a city that is not
-- in it. A city missing from the dimension would lose its rows here, and the
-- reconciliation reconcile_conditions_vs_silver fails on the difference, loudly. The
-- join also makes the dimension a parent, which the job that builds this table builds
-- first, so the table never reads a dimension a job has not made.

-- Incremental, because the table is about 5 million rows by 37 columns in prod and
-- rebuilding it whole needs more memory than a run has (README, "The Open-Meteo
-- models"). A key (city, hour) is rebuilt when either input row for it, the day-0
-- previous-runs row or the air-quality row, was loaded after the newest one this table
-- has already read: dlt's merge writes the id of its load into each row it loads, again
-- or for the first time, and the table keeps the id of each input row it used. A time
-- window would miss what the backfill delivers late (air quality for older dates after
-- the weather of later ones), and leave those hours incomplete for good. The predicate
-- reads each input's own newest id back from this table; a key whose air quality
-- arrives before its weather is rebuilt when the weather does.
-- `dbt run --full-refresh --select fct_conditions_hourly` rebuilds it whole, and is the
-- operation that needs the memory.

{{
    config(
        materialized='incremental',
        unique_key=['city_id', 'valid_at'],
        incremental_strategy='delete+insert',
        on_schema_change='fail'
    )
}}

{% if is_incremental() %}

    with changed as (

        select
            city_id,
            valid_at
        from {{ ref('stg_open_meteo__previous_runs') }}
        where
            lead_day = 0
            and dlt_load_id > (
                select coalesce(max(built.previous_runs_load_id), 0) from {{ this }} as built
            )

        union

        select
            city_id,
            valid_at
        from {{ ref('stg_open_meteo__air_quality') }}
        where dlt_load_id > (
            select coalesce(max(built.air_quality_load_id), 0) from {{ this }} as built
        )

    )

{% endif %}

select
    w.city_id,
    w.valid_at,
    w.temperature_c,
    w.relative_humidity_pct,
    w.dew_point_c,
    w.surface_pressure_hpa,
    w.precipitation_mm,
    w.cloud_cover_pct,
    w.wind_speed_kmh,
    w.wind_direction_deg,
    w.wind_gusts_kmh,
    w.shortwave_radiation_wm2,
    w.direct_radiation_wm2,
    w.diffuse_radiation_wm2,
    w.uv_index,
    w.is_day,
    w.wet_bulb_temperature_c,
    w.vapour_pressure_deficit_kpa,
    w.sunshine_duration_s,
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
    a.fetched_at as air_quality_fetched_at,
    w.dlt_load_id as previous_runs_load_id,
    a.dlt_load_id as air_quality_load_id,
    (
        w.temperature_c is not null
        and w.relative_humidity_pct is not null
        and w.dew_point_c is not null
        and w.surface_pressure_hpa is not null
        and w.precipitation_mm is not null
        and w.cloud_cover_pct is not null
        and w.wind_speed_kmh is not null
        and w.wind_direction_deg is not null
        and w.wind_gusts_kmh is not null
        and w.shortwave_radiation_wm2 is not null
        and w.direct_radiation_wm2 is not null
        and w.diffuse_radiation_wm2 is not null
        and w.uv_index is not null
        and w.is_day is not null
        and w.wet_bulb_temperature_c is not null
        and w.vapour_pressure_deficit_kpa is not null
        and w.sunshine_duration_s is not null
        and a.fetched_at is not null
        and a.pm10_ugm3 is not null
        and a.pm2_5_ugm3 is not null
        and a.carbon_monoxide_ugm3 is not null
        and a.nitrogen_dioxide_ugm3 is not null
        and a.sulphur_dioxide_ugm3 is not null
        and a.ozone_ugm3 is not null
        and a.dust_ugm3 is not null
        and a.uv_index_cams is not null
        and a.us_aqi is not null
        and a.european_aqi is not null
    ) as is_complete
from {{ ref('stg_open_meteo__previous_runs') }} as w
{% if is_incremental() %}
    inner join changed
        on w.city_id = changed.city_id and w.valid_at = changed.valid_at
{% endif %}
inner join {{ ref('dim_endurance_city') }} as c
    on w.city_id = c.city_id
left join {{ ref('stg_open_meteo__air_quality') }} as a
    on w.city_id = a.city_id and w.valid_at = a.valid_at
where w.lead_day = 0
