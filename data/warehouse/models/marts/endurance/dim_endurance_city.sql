-- Gold: one row per city the project follows. The pipeline's own columns
-- (`in_staging`, `selection_note`) stay in silver.
--
-- The ACSM heat region comes from the seed by the city's Koppen class. The join is a
-- left join on purpose: a class the seed lacks must leave the region null, where the
-- `not_null` test of the column fails the build, instead of dropping the city from
-- the dimension (which would only show, later, as missing rows in the facts).

select
    c.city_id,
    c.city_name,
    c.country_code,
    c.continent,
    c.latitude,
    c.longitude,
    c.elevation_m,
    c.timezone,
    c.population,
    c.koppen_class,
    r.acsm_heat_region
from {{ ref('stg_open_meteo__cities') }} as c
left join {{ ref('endurance_acsm_heat_regions') }} as r
    on c.koppen_class = r.koppen_class
