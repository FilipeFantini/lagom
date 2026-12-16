-- Gold: what the rule engine says about each city's newest forecast issue, one row for each
-- city, hour (UTC), model (A or B) and sport (running or cycling).
--
-- "Newest" is the issue with the largest `issued_at` of the city, not of the table, as in
-- fct_forecast_hourly, so a city whose last run failed keeps its own last issue and gets
-- exactly one. No SQL here reads the clock, so the model gives the same rows whenever it is
-- built. The engine writes one verdict for each hour of the issue and nothing else: the hours
-- before the issue (which it reads for the air quality's windows) are never stored, and
-- reconcile_verdicts_vs_forecast checks that every hour of fct_forecast_hourly has all four.
--
-- `level` is null where the hour could not be judged: a rule's variable could not be computed
-- and no judged rule reached its unfavourable limit. Null is never favourable.

with latest as (

    select
        city_id,
        max(issued_at) as issued_at
    from {{ source('endurance', 'endurance_verdict_by_issue') }}
    group by city_id

)

select
    v.city_id,
    v.valid_at,
    v.model,
    v.sport,
    v.issued_at,
    v.level,
    v.deciding_rules,
    v.unjudged_rules,
    v.rule_version,
    v.wbgt_c,
    v.us_aqi,
    v.wind_chill_c,
    v.precipitation_mm,
    v.uv_index,
    v.wind_speed_kmh,
    v.wind_gusts_kmh
from {{ source('endurance', 'endurance_verdict_by_issue') }} as v
inner join latest
    on v.city_id = latest.city_id and v.issued_at = latest.issued_at
