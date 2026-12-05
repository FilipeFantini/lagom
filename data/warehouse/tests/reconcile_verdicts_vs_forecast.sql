{{ config(meta={'dagster': {'ref': {'name': 'fct_endurance_verdict_hourly'}}}) }}

-- The verdicts of a city are of the forecast issue gold serves, and there are four for each
-- of its hours: two models (A and B) by two sports (running and cycling). Returns a row, and
-- so fails, for each city whose issue differs between the two tables or that is in one table
-- and not the other, for each city whose verdict rows are not four times its forecast
-- hours, and for each (city, hour, model, sport) the forecast has and the verdicts lack.
--
-- The count alone would pass a table with a hole in one place and a duplicate in another, so
-- the hours are compared one by one as well. The verdicts are stored from the forecast table
-- in the run's step before the dbt step that builds them, so the two issues must be the same;
-- a verdict step that was skipped, or stored an older issue, fails here. The multiplier
-- is written out, not counted from the verdicts, so a model or a sport that vanished fails.

with forecast as (
    select
        city_id,
        min(issued_at) as issued_at,
        max(issued_at) as newest_issued_at,
        count(*) as forecast_hours
    from {{ ref('fct_forecast_hourly') }}
    group by city_id
),

verdicts as (
    select
        city_id,
        min(issued_at) as issued_at,
        max(issued_at) as newest_issued_at,
        count(*) as verdict_rows
    from {{ ref('fct_endurance_verdict_hourly') }}
    group by city_id
),

by_city as (
    select
        coalesce(f.city_id, v.city_id) as city_id,
        'issue or count' as problem,
        f.issued_at as forecast_issued_at,
        v.issued_at as verdict_issued_at,
        f.forecast_hours * 2 * 2 as expected_rows,
        v.verdict_rows as found_rows,
        cast(null as timestamp with time zone) as valid_at,
        cast(null as varchar) as model_name,
        cast(null as varchar) as sport
    from forecast as f
    full outer join verdicts as v
        on f.city_id = v.city_id
    where
        f.city_id is null
        or v.city_id is null
        or f.issued_at <> f.newest_issued_at
        or v.issued_at <> v.newest_issued_at
        or f.issued_at <> v.issued_at
        or v.verdict_rows <> f.forecast_hours * 2 * 2
),

expected as (
    select
        f.city_id,
        f.valid_at,
        m.model,
        s.sport
    from {{ ref('fct_forecast_hourly') }} as f
    cross join (values ('A'), ('B')) as m (model)
    cross join (values ('running'), ('cycling')) as s (sport)
),

missing as (
    select
        e.city_id,
        'hour without a verdict' as problem,
        cast(null as timestamp with time zone) as forecast_issued_at,
        cast(null as timestamp with time zone) as verdict_issued_at,
        cast(null as bigint) as expected_rows,
        cast(null as bigint) as found_rows,
        e.valid_at,
        e.model as model_name,
        e.sport
    from expected as e
    left join {{ ref('fct_endurance_verdict_hourly') }} as v
        on
            e.city_id = v.city_id
            and e.valid_at = v.valid_at
            and e.model = v.model
            and e.sport = v.sport
    where v.city_id is null
)

select * from by_city
union all
select * from missing
