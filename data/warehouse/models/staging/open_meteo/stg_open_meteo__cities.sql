-- Silver: the city list the pipeline last loaded, typed. Bronze replaces it on
-- every live run, so it holds the cities of the environment: all of them in
-- prod, the five of the dev subset in dev. `in_staging` flags that subset and
-- keeps the name of the retired staging environment (ADR-0060): bronze's
-- columns are frozen.

select
    city_id::text as city_id,
    name::text as city_name,
    country_code::text as country_code,
    continent::text as continent,
    latitude::double precision as latitude,
    longitude::double precision as longitude,
    elevation_m::bigint as elevation_m,
    timezone::text as timezone,
    population::bigint as population,
    koppen_class::text as koppen_class,
    in_staging::boolean as in_staging,
    selection_note::text as selection_note
from {{ source('open_meteo', 'cities') }}
