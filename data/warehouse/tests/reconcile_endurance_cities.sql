-- Every city in a fact table is in the dimension, and the dimension is the city
-- list silver holds. Returns a row, and so fails, for a city a fact table has
-- and the dimension has not, and for a dimension that differs in size from the
-- silver list.

select
    'conditions' as fact_table,
    facts.city_id
from {{ ref('fct_conditions_hourly') }} as facts
where facts.city_id not in (select cities.city_id from {{ ref('dim_endurance_city') }} as cities)
group by facts.city_id

union all

select
    'forecast' as fact_table,
    facts.city_id
from {{ ref('fct_forecast_hourly') }} as facts
where facts.city_id not in (select cities.city_id from {{ ref('dim_endurance_city') }} as cities)
group by facts.city_id

union all

select
    'dimension size differs from silver' as fact_table,
    null as city_id
where
    (select count(*) from {{ ref('dim_endurance_city') }})
    <> (select count(*) from {{ ref('stg_open_meteo__cities') }})
