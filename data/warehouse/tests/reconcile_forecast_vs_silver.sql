{{ config(meta={'dagster': {'ref': {'name': 'fct_forecast_hourly'}}}) }}

-- The forecast table has one row for each city and hour of the city's newest
-- issue, from the issue's own hour on, and no other. The newest issue is found
-- here again, from silver, by ranking the issues of each city instead of taking a
-- maximum, so the two ways must agree. Returns a row, and so fails, if not.

with ranked as (
    select
        city_id,
        valid_at,
        issued_at,
        dense_rank() over (partition by city_id order by issued_at desc) as issue_rank
    from {{ ref('stg_open_meteo__forecast') }}
),

silver as (
    select count(*) as forecast_hours
    from (
        select distinct
            city_id,
            valid_at
        from ranked
        where issue_rank = 1 and valid_at >= issued_at
    ) as hours
),

fct as (
    select count(*) as fct_rows from {{ ref('fct_forecast_hourly') }}
)

select
    silver.forecast_hours as silver_forecast_hours,
    fct.fct_rows
from silver
cross join fct
where silver.forecast_hours <> fct.fct_rows
