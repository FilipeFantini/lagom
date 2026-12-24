{{ config(meta={'dagster': {'ref': {'name': 'fct_endurance_study_reduction'}}}) }}

-- With every component kept nothing is lost, so model C must give model B's level (ADR-0057,
-- decision 6). An hour whose value sits on a limit can fall to its other side by rounding: one
-- in a thousand is allowed. Returns a row, and so fails, above that.

with every_component as (
    select
        sum(hours) as hours,
        sum(same_level) as same_level
    from {{ ref('fct_endurance_study_reduction') }}
    where
        components = (
            select max(m.components) from {{ ref('fct_endurance_study_reduction') }} as m
        )
)

select
    hours,
    same_level
from every_component
where same_level < 0.999 * hours
