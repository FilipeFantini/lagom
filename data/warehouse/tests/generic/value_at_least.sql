{#
  Fails for every row whose value is below min_value.
  A null value is not returned: pair this with not_null where null matters.
#}
{% test value_at_least(model, column_name, min_value) %}

select {{ column_name }} as out_of_range_value
from {{ model }}
where {{ column_name }} < {{ min_value }}

{% endtest %}
