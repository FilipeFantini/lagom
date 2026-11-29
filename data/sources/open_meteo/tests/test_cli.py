from datetime import date
from typing import Any

import pytest

import pipeline
from conftest import NOW


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        ([], "the following arguments are required: command"),
        (["live", "--cities", "all"], "--destination"),
        (["live", "--destination", "duckdb"], "--cities"),
        (["history", "--destination", "duckdb", "--cities", "all"], "--max-weighted-calls"),
        (["live", "--destination", "duckdb", "--cities", "some"], "invalid choice: 'some'"),
        (
            ["live", "--destination", "duckdb", "--cities", "all", "--resources", "era5"],
            "invalid choice: 'era5'",
        ),
        (
            ["history", "--destination", "duckdb", "--cities", "all", "--max-weighted-calls", "9"]
            + ["--since", "February"],
            "is not a date",
        ),
        (
            ["history", "--destination", "duckdb", "--cities", "all", "--max-weighted-calls", "9"]
            + ["--min-days", "0"],
            "is not a whole number of at least 1",
        ),
    ],
)
def test_bad_arguments_are_refused(
    argv: list[str], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        pipeline.main(argv, NOW)

    assert exit_info.value.code == 2
    assert message in capsys.readouterr().err


def test_history_arguments_reach_the_run_and_the_remainder_is_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    received: dict[str, Any] = {}

    def fake(destination: str, **kwargs: Any) -> pipeline.RunReport:
        received.update(kwargs, destination=destination)
        return pipeline.RunReport(
            rows={"open_meteo_era5": 336},
            requests=2,
            weighted_calls=3.2,
            remaining_requests=40,
            remaining_weighted_calls=91.5,
            waiting_pairs=7,
        )

    monkeypatch.setattr(pipeline, "run_history", fake)

    code = pipeline.main(
        ["history", "--destination", "duckdb", "--cities", "staging", "--max-weighted-calls", "50"]
        + ["--since", "2024-03-01", "--until", "2024-04-01", "--resources", "era5"]
        + ["--min-days", "3"],
        NOW,
    )

    assert code == 0
    assert received == {
        "destination": "duckdb",
        "now": NOW,
        "subset": "staging",
        "max_weighted_calls": 50.0,
        "resources": ["era5"],
        "since": date(2024, 3, 1),
        "until": date(2024, 4, 1),
        "min_days": 3,
    }
    out = capsys.readouterr().out
    assert "handed to dlt: 336 rows for open_meteo_era5" in out
    assert "weighted calls this run: 3.2 (2 requests)" in out
    assert "remaining: 40 requests, 91.5 weighted calls; run again to continue" in out
    assert "waiting: 7 (resource, city) pairs with too few days pending" in out


def test_a_finished_history_prints_no_remainder(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(pipeline, "run_live", lambda *a, **k: pipeline.RunReport())

    pipeline.main(["live", "--destination", "duckdb", "--cities", "all"], NOW)

    assert "remaining" not in capsys.readouterr().out
