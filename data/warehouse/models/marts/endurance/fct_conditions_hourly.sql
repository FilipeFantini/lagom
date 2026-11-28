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
inner join {{ ref('dim_endurance_city') }} as c
    on w.city_id = c.city_id
left join {{ ref('stg_open_meteo__air_quality') }} as a
    on w.city_id = a.city_id and w.valid_at = a.valid_at
where w.lead_day = 0
