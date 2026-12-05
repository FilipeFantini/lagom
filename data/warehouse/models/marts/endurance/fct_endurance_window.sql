-- Gold: the favourable windows of each city's newest issue: a window is a maximal run of
-- consecutive hours whose level is favourable, for one city, model and sport. `window_end` is
-- the end of the last hour, so a window is the half-open interval [window_start, window_end).
--
-- Gaps and islands: number the favourable hours of a city, model and sport in time order and
-- take each hour's time minus its number of hours. Two favourable hours with no hour between
-- them give the same value, so a run shares one; any hour that is not favourable (caution,
-- unfavourable, not judged) or missing from the issue makes the next one jump ahead, and
-- starts the next run. The value is only a label of the run and is not a column of the table.
-- No SQL here reads the clock.

with favourable as (

    select
        city_id,
        model,
        sport,
        issued_at,
        valid_at,
        row_number() over (
            partition by city_id, model, sport
            order by valid_at
        ) as hour_number
    from {{ ref('fct_endurance_verdict_hourly') }}
    where level = 'favourable'

)

select
    city_id,
    model,
    sport,
    issued_at,
    min(valid_at) as window_start,
    max(valid_at) + interval '1 hour' as window_end,
    count(*) as hours
from favourable
group by
    city_id,
    model,
    sport,
    issued_at,
    valid_at - hour_number * interval '1 hour'
