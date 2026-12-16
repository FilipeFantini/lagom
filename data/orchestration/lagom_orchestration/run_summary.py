"""The text of the daily run summary sent to Telegram (ADR-0062, decision 4).

Pure: the sensor in alarm.py reads the runs from Dagster and passes them here.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True)
class FinishedRun:
    job: str
    succeeded: bool
    ended_at: datetime  # timezone-aware, UTC


def summarize(
    jobs: Sequence[str],
    runs: Iterable[FinishedRun],
    last_success: dict[str, datetime],
    now: datetime,
) -> str:
    if now.tzinfo is None:
        raise ValueError("`now` must be timezone-aware")

    window_start = now - timedelta(hours=24)
    ok = dict.fromkeys(jobs, 0)
    failed = dict.fromkeys(jobs, 0)
    for run in runs:
        if run.job not in ok or not (window_start <= run.ended_at <= now):
            continue
        if run.succeeded:
            ok[run.job] += 1
        else:
            failed[run.job] += 1

    silent = [job for job in jobs if ok[job] == 0]
    lines = [f"Lagom, runs of the last 24 h (to {now:%Y-%m-%d %H:%M} UTC)", ""]
    if silent:
        lines.append("No success in 24 h:")
        for job in silent:
            when = last_success.get(job)
            when_text = f"{when:%Y-%m-%d %H:%M UTC}" if when is not None else "never"
            lines.append(f"- {job}: last success {when_text}")
        lines.append("")
    for job in jobs:
        mark = "!!" if job in silent or failed[job] else "ok"
        lines.append(f"{mark} {job}: {ok[job]} ok, {failed[job]} failed")
    return "\n".join(lines)
