-- Silver earthquakes that have no magnitude: USGS publishes one now and then
-- (aka2026xhqfom, 2026-11-24). They stay in silver and out of gold
-- (fct_earthquakes), so the count is surfaced here instead of hidden. Severity
-- is warn: dbt prints "WARN <n>" and the build still succeeds, because the
-- exclusion is the rule, not a failure. When USGS revises one with a
-- magnitude, the event leaves this list and enters gold on the next build.

{{ config(severity='warn') }}

select
    event_id,
    event_time,
    updated_at,
    place
from {{ ref('stg_usgs__events') }}
where
    event_type = 'earthquake'
    and magnitude is null
