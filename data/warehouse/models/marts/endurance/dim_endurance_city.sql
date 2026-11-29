-- Gold: one row per city the project follows. The pipeline's own columns
-- (`in_staging`, `selection_note`) stay in silver.

select
    city_id,
    city_name,
    country_code,
    continent,
    latitude,
    longitude,
    elevation_m,
    timezone,
    population
from {{ ref('stg_open_meteo__cities') }}
