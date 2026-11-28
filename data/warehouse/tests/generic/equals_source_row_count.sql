{#
  Fails when a model has a different number of rows from a source table: a model
  that is its source row for row (typed and renamed, no filter or join). The source
  is read live, so a load that lands between the model's build and this test shows
  up as a mismatch: build again.
#}
{% test equals_source_row_count(model, source_name, table_name) %}

select
    model_rows,
    source_rows
from (
    select
        (select count(*) from {{ model }}) as model_rows,
        (select count(*) from {{ source(source_name, table_name) }}) as source_rows
) as counts
where model_rows <> source_rows

{% endtest %}
