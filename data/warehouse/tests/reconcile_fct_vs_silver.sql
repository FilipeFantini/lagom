{{ config(meta={'dagster': {'ref': {'name': 'fct_earthquakes'}}}) }}

-- The fact table is silver filtered to earthquakes that have a magnitude and
-- nothing else, so the counts must match. The two filters are written out here
-- again, the same as in fct_earthquakes: if gold dropped or added any other
-- row, the counts would differ. Returns a row, and so fails, if not.
-- The earthquakes the second filter leaves out are counted, as a warning, by
-- warn_silver_earthquakes_without_magnitude.

with silver as (
    select count(*) as earthquake_rows
    from {{ ref('stg_usgs__events') }}
    where
        event_type = 'earthquake'
        and magnitude is not null
),

fct as (
    select count(*) as fct_rows from {{ ref('fct_earthquakes') }}
)

select
    silver.earthquake_rows as silver_earthquake_rows,
    fct.fct_rows
from silver
cross join fct
where silver.earthquake_rows <> fct.fct_rows
