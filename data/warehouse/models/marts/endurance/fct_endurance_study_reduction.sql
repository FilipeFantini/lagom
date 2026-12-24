-- Gold: how much of model B's advice survives when the variables are reduced to a few principal
-- components (model C), for each city over the test months. The Dagster asset
-- `endurance/study` computes it (ADR-0065); this model gives it its contract and tests.
-- The row with 0 components is model A, the ordinary forecast, over the same hours.

select
    r.city_id,
    r.components,
    r.variance_kept,
    r.hours,
    r.same_level,
    r.approved,
    r.approved_b_restricted,
    r.window_from,
    r.window_to,
    r.rule_version
from {{ source('endurance', 'endurance_study_reduction') }} as r
inner join {{ ref('dim_endurance_city') }} as c on r.city_id = c.city_id
