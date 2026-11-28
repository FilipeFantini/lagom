-- Silver: what the weather model said for each city and hour, `lead_day` days
-- before it. Lead 0 is the model's own value for the hour, with every variable,
-- and is the project's history. Leads 1 to 7 are the forecasts issued that many
-- days earlier, with five core variables; the other twelve columns are null on
-- those rows, by design.
--
-- `dlt_load_id` is the load that last wrote the row: dlt's merge replaces a row it loads
-- again, load id included. fct_conditions_hourly reads it to rebuild only what a load
-- changed. dlt writes it as text with a varying number of decimals, so it is a number here.

select
    city_id::text as city_id,
    valid_at::timestamptz as valid_at,
    lead_day::bigint as lead_day,
    _dlt_load_id::numeric(20, 8) as dlt_load_id,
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
from {{ source('open_meteo', 'previous_runs') }}
