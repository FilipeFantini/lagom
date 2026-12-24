"""A board's charts are cut out of dct's SVG whole, or not at all (ADR-0066)."""

import json

import pytest

from lagom_orchestration.portal.charts import read_board

CHART = """
<g class="dbt-chart" data-chart-id="{name}" data-chart-type="{kind}">
  <defs><clipPath id="c"><rect width="200" height="100"/></clipPath></defs>
  <g clip-path="url(#c)">{marks}</g>
</g>"""
MARK = '<g class="tip"><title>Cairo</title><rect class="heat" x="10" y="{y}" width="5"/></g>'


def _svg(marks: str = MARK.format(y=20), name: str = "by_hour", kind: str = "custom") -> str:
    chart = CHART.format(name=name, kind=kind, marks=marks)
    return f'<svg xmlns="http://www.w3.org/2000/svg">{chart}</svg>'


DATA = json.dumps({"queries": {"clock": {"rows": [{"city_name": "Cairo"}]}}})


def test_a_chart_keeps_its_size_marks_classes_and_titles() -> None:
    board = read_board(_svg(), DATA)
    drawing = board.charts["by_hour"]
    assert (drawing.width, drawing.height) == (200, 100)
    assert drawing.body == MARK.format(y=20).replace("/>", " />")
    assert board.rows == {"clock": [{"city_name": "Cairo"}]}


def test_only_the_custom_charts_are_taken() -> None:
    assert read_board(_svg(kind="table"), DATA).charts == {}


def test_a_chart_with_a_row_below_its_height_is_refused() -> None:
    """dct cuts it without a word: eight cities were missing from a page before this check."""
    with pytest.raises(RuntimeError, match="by_hour: a mark at 10,120 is cut by 200x100"):
        read_board(_svg(MARK.format(y=120)), DATA)


def test_an_empty_chart_and_another_shape_of_svg_are_refused() -> None:
    with pytest.raises(RuntimeError, match="by_hour drew nothing"):
        read_board(_svg(""), DATA)
    with pytest.raises(RuntimeError, match="no longer has the shape"):
        read_board(_svg().replace(' clip-path="url(#c)"', ""), DATA)
