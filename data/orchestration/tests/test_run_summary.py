"""The daily run summary text (run_summary.py) is pure: it is tested by its
exact output, without Dagster or Telegram."""

from datetime import UTC, datetime, timedelta

from lagom_orchestration.run_summary import FinishedRun, summarize

NOW = datetime(2026, 12, 16, 21, 0, tzinfo=UTC)
TWO_DAYS_AGO = datetime(2026, 12, 14, 21, 0, tzinfo=UTC)


def _run(job: str, hours_ago: float, succeeded: bool) -> FinishedRun:
    return FinishedRun(job=job, succeeded=succeeded, ended_at=NOW - timedelta(hours=hours_ago))


def test_all_healthy_has_no_silent_section_and_every_line_is_ok():
    runs = [
        _run("orders", 1, True),
        _run("orders", 5, True),
        _run("metrics", 2, True),
    ]
    text = summarize(["orders", "metrics"], runs, {}, NOW)
    assert "No success in 24 h:" not in text
    lines = text.split("\n")
    assert lines[2:] == ["ok orders: 2 ok, 0 failed", "ok metrics: 1 ok, 0 failed"]


def test_a_job_with_a_failure_and_a_success_is_marked_but_not_silent():
    runs = [_run("orders", 1, True), _run("orders", 3, False)]
    last_success = {"orders": datetime(2026, 12, 16, 20, 0, tzinfo=UTC)}
    text = summarize(["orders"], runs, last_success, NOW)
    assert "No success in 24 h:" not in text
    assert text.split("\n")[2] == "!! orders: 1 ok, 1 failed"


def test_a_job_with_no_run_in_the_window_is_silent_with_its_last_success():
    runs = [_run("metrics", 2, True)]
    text = summarize(["orders", "metrics"], runs, {"orders": TWO_DAYS_AGO}, NOW)
    lines = text.split("\n")
    assert "- orders: last success 2026-12-14 21:00 UTC" in lines
    assert "!! orders: 0 ok, 0 failed" in lines


def test_a_job_that_never_succeeded_shows_never():
    text = summarize(["orders"], [], {}, NOW)
    assert "- orders: last success never" in text.split("\n")


def test_a_run_of_a_job_not_in_jobs_is_ignored():
    runs = [_run("orders", 1, True), _run("ghost", 2, False)]
    text = summarize(["orders"], runs, {}, NOW)
    assert "ghost" not in text
    assert text.split("\n")[2] == "ok orders: 1 ok, 0 failed"


def test_runs_outside_the_window_are_dropped():
    too_old = FinishedRun(job="orders", succeeded=True, ended_at=NOW - timedelta(hours=25))
    future = FinishedRun(job="orders", succeeded=True, ended_at=NOW + timedelta(hours=1))
    text = summarize(["orders"], [too_old, future], {}, NOW)
    assert text.split("\n")[-1] == "!! orders: 0 ok, 0 failed"


def test_a_naive_now_raises():
    try:
        summarize(["orders"], [], {}, datetime(2026, 12, 16, 21, 0))
    except ValueError:
        pass
    else:
        raise AssertionError("a naive `now` must raise ValueError")


def test_exact_full_text_for_one_small_case():
    runs = [_run("orders", 1, True), _run("orders", 6, True)]
    text = summarize(["orders", "metrics"], runs, {}, NOW)
    assert text == (
        "Lagom, runs of the last 24 h (to 2026-12-16 21:00 UTC)\n"
        "\n"
        "No success in 24 h:\n"
        "- metrics: last success never\n"
        "\n"
        "ok orders: 2 ok, 0 failed\n"
        "!! metrics: 0 ok, 0 failed"
    )
