-- Silver: every forecast issue Open-Meteo gave, typed and renamed. One row per
-- city, hour forecast and issue (`issued_at`, the hour the run was made). Nothing
-- is dropped here: bronze keeps the issues until `lake_maintenance` deletes those
-- older than the environment's retention (7 days in staging, 30 in prod), and
-- gold serves the newest one.
--
-- The columns are listed instead of `select *`: if bronze loses or retypes one of
-- them, this model fails to build and names it (protocol 16.3). Units are in the
-- names; they are Open-Meteo's defaults, which the pipeline never overrides.
-- `is_day` arrives as 0 or 1 in a double; any other value becomes null, which
-- the not_null test turns into a failure.
--
-- Times are cast with `timestamptz`, not `timestamp with time zone`: dbt's unit
-- tests inject their inputs before the first `with` in the SQL, and that phrase
-- would be taken for it.

select
    city_id::text as city_id,
    valid_at::timestamptz as valid_at,
    issued_at::timestamptz as issued_at,
    temperature_2m::double precision as temperature_c,
    relative_humidity_2m::double precision as relative_humidity_pct,
    dew_point_2m::double precision as dew_point_c,
    surface_pressure::double precision as surface_pressure_hpa,
    precipitation::double precision as precipitation_mm,
    cloud_cover::double precision as cloud_cover_pct,
    wind_speed_10m::double precision as wind_speed_kmh,
    wind_direction_10m::double precision as wind_direction_deg,
    wind_gusts_10m::double precision as wind_gusts_kmh,
    shortwave_radiation::double precision as shortwave_radiation_wm2,
    direct_radiation::double precision as direct_radiation_wm2,
    diffuse_radiation::double precision as diffuse_radiation_wm2,
    uv_index::double precision as uv_index,
    case when is_day = 1 then true when is_day = 0 then false end as is_day,
    wet_bulb_temperature_2m::double precision as wet_bulb_temperature_c,
    vapour_pressure_deficit::double precision as vapour_pressure_deficit_kpa,
    sunshine_duration::double precision as sunshine_duration_s
from {{ source('open_meteo', 'forecast') }}
