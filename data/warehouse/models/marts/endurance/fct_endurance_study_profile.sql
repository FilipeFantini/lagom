-- Gold: what the last year of hours says about each city, by local month and hour. The Dagster
-- asset `endurance/study` counts them with the rule engine (ADR-0065); this model gives the
-- counts their contract and tests, and holds only the cities of the dimension. The shares are
-- left to the reader: a share of shares would weigh a short month as a long one.

select
    p.city_id,
    p.sport,
    p.local_month,
    p.local_hour,
    p.hours,
    p.unjudged_hours,
    p.a_favourable,
    p.b_favourable,
    p.b_caution,
    p.b_unfavourable,
    p.a_favourable_b_caution,
    p.a_favourable_b_unfavourable,
    p.heat_hours,
    p.air_hours,
    p.sun_hours,
    p.wind_hours,
    p.rain_hours,
    p.cold_hours,
    p.window_from,
    p.window_to,
    p.rule_version
from {{ source('endurance', 'endurance_study_profile') }} as p
inner join {{ ref('dim_endurance_city') }} as c on p.city_id = c.city_id
