-- Gold: the rule set of the endurance monitor, one row for each rule, severity, sport and
-- heat region of the seed, with the seed's columns and whether model A applies the rule.
--
-- Model A applies the rules whose every input is a conventional variable: temperature,
-- precipitation, wind speed and wind gusts (ADR-0058, decision 8). The membership is read off
-- the `inputs` column, not configured, as the rule engine reads it. The list is written here
-- and in the engine (`CONVENTIONAL` in endurance/rules.py): a test of the orchestration
-- project fails if the two ever differ.
--
-- The join back to the seed is a left join, so a rule with no input leaves `in_model_a` null,
-- which the `not_null` test of the column fails, instead of the rule vanishing from the table.

with inputs as (

    select
        rule_id,
        severity,
        sport,
        heat_region,
        unnest(string_to_array(inputs, ' ')) as input_name
    from {{ ref('endurance_rules') }}

),

model_a as (

    select
        rule_id,
        severity,
        sport,
        heat_region,
        bool_and(
            input_name in ('temperature_c', 'precipitation_mm', 'wind_speed_kmh', 'wind_gusts_kmh')
        ) as in_model_a
    from inputs
    group by rule_id, severity, sport, heat_region

)

select
    r.rule_id,
    r.severity,
    r.variable,
    r.comparator,
    r.limit_value,
    r.sport,
    r.heat_region,
    r.inputs,
    r.citation,
    r.source_url,
    r.note,
    a.in_model_a
from {{ ref('endurance_rules') }} as r
left join model_a as a
    on
        r.rule_id = a.rule_id
        and r.severity = a.severity
        and r.sport = a.sport
        and r.heat_region = a.heat_region
