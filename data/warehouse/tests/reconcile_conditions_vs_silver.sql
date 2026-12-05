{{ config(meta={'dagster': {'ref': {'name': 'fct_conditions_hourly'}}}) }}

-- The conditions table has one row for each city and hour that Previous Runs has
-- a day-0 value for, and no other. The count of distinct (city, hour) is
-- written out here again from silver, not read from gold: if the join to air
-- quality dropped or doubled an hour, the counts would differ. Returns a row, and
-- so fails, if not.

with silver as (
    select count(*) as history_hours
    from (
        select distinct
            city_id,
            valid_at
        from {{ ref('stg_open_meteo__previous_runs') }}
        where lead_day = 0
    ) as hours
),

fct as (
    select count(*) as fct_rows from {{ ref('fct_conditions_hourly') }}
)

select
    silver.history_hours as silver_history_hours,
    fct.fct_rows
from silver
cross join fct
where silver.history_hours <> fct.fct_rows
