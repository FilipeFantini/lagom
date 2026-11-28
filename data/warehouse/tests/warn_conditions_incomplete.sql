-- Hours of history that are not complete: a weather variable, the air-quality
-- row or one of its ten non-pollen variables is missing (fct_conditions_hourly,
-- is_complete). They stay in gold, flagged; this counts them by city on every
-- build so they are seen. Severity is warn: dbt prints "WARN <n>" and the build
-- still succeeds, because the flag is the rule, not a failure. During the first
-- backfill the air-quality history can trail the weather's by a chunk.

{{ config(severity='warn') }}

select
    city_id,
    count(*) as incomplete_hours,
    min(valid_at) as first_incomplete_hour,
    max(valid_at) as last_incomplete_hour
from {{ ref('fct_conditions_hourly') }}
where not is_complete
group by city_id
