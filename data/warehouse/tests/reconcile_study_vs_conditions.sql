{{ config(meta={'dagster': {'ref': {'name': 'fct_endurance_study_profile'}}}) }}

-- The study counted every hour of the year it says it read, once for each sport, and its parts
-- add up. The hours are counted here from gold's conditions between the study's own first and
-- last hour, so an hour that was dropped, or counted twice, fails. Returns a row for each city
-- and sport that differs.
-- The job that computes the study builds this model next, and no other run is between the two.

with study as (
    select
        city_id,
        sport,
        min(window_from) as window_from,
        max(window_to) as window_to,
        sum(hours) as judged_hours,
        sum(hours + unjudged_hours) as study_hours,
        sum(b_favourable + b_caution + b_unfavourable) as b_hours,
        sum(a_favourable) as a_favourable,
        sum(b_favourable + a_favourable_b_caution + a_favourable_b_unfavourable)
            as approved_split
    from {{ ref('fct_endurance_study_profile') }}
    group by
        city_id,
        sport
),

conditions as (
    select
        s.city_id,
        s.sport,
        count(h.valid_at) as condition_hours
    from study as s
    left join {{ ref('fct_conditions_hourly') }} as h
        on
            s.city_id = h.city_id
            and h.valid_at between s.window_from and s.window_to
    group by
        s.city_id,
        s.sport
)

select
    s.city_id,
    s.sport,
    s.study_hours,
    c.condition_hours,
    s.judged_hours,
    s.b_hours,
    s.a_favourable,
    s.approved_split
from study as s
inner join conditions as c on s.city_id = c.city_id and s.sport = c.sport
where
    s.study_hours <> c.condition_hours
    or s.judged_hours <> s.b_hours
    -- B has every rule A has, so whatever B approves A approves too.
    or s.a_favourable <> s.approved_split
