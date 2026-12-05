{{ config(meta={'dagster': {'ref': {'name': 'dim_endurance_city'}}}) }}

-- The dimension is the city list silver holds, no more and no fewer. Returns a
-- row, and so fails, if the counts differ.

with silver as (
    select count(*) as city_rows from {{ ref('stg_open_meteo__cities') }}
),

dim as (
    select count(*) as dim_rows from {{ ref('dim_endurance_city') }}
)

select
    silver.city_rows as silver_city_rows,
    dim.dim_rows
from silver
cross join dim
where silver.city_rows <> dim.dim_rows
