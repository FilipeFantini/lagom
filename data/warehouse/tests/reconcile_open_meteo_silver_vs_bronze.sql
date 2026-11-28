-- Silver is bronze, typed and renamed, one row for one: no filter, no ranking, no
-- join. So each silver table has as many rows as its bronze table. Returns a row,
-- and so fails, for each table where it does not.
-- Bronze is read live: a load that lands between the silver build and this test
-- shows up as a mismatch; re-run the build.

with counts as (
    select
        'cities' as bronze_table,
        (select count(*) from {{ ref('stg_open_meteo__cities') }}) as silver_rows,
        (select count(*) from {{ source('open_meteo', 'cities') }}) as bronze_rows
    union all
    select
        'forecast' as bronze_table,
        (select count(*) from {{ ref('stg_open_meteo__forecast') }}) as silver_rows,
        (select count(*) from {{ source('open_meteo', 'forecast') }}) as bronze_rows
    union all
    select
        'air_quality' as bronze_table,
        (select count(*) from {{ ref('stg_open_meteo__air_quality') }}) as silver_rows,
        (select count(*) from {{ source('open_meteo', 'air_quality') }}) as bronze_rows
    union all
    select
        'previous_runs' as bronze_table,
        (select count(*) from {{ ref('stg_open_meteo__previous_runs') }}) as silver_rows,
        (select count(*) from {{ source('open_meteo', 'previous_runs') }}) as bronze_rows
    union all
    select
        'era5' as bronze_table,
        (select count(*) from {{ ref('stg_open_meteo__era5') }}) as silver_rows,
        (select count(*) from {{ source('open_meteo', 'era5') }}) as bronze_rows
)

select
    bronze_table,
    silver_rows,
    bronze_rows
from counts
where silver_rows <> bronze_rows
