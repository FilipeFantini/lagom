"""The memory peak a run's steps log, read from the container's cgroup."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from lagom_orchestration.memory import (
    log_memory_peak,
    memory_events,
    memory_peak_mib,
    resident_peaks_mib,
)


class _Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, message: str) -> None:
        self.lines.append(message)


def test_the_memory_peak_is_read_from_the_cgroup_in_mib(tmp_path: Path) -> None:
    peak = tmp_path / "memory.peak"
    peak.write_text("805306368\n")
    assert memory_peak_mib(peak) == 768.0


def test_a_kernel_without_the_memory_peak_gives_none(tmp_path: Path) -> None:
    assert memory_peak_mib(tmp_path / "missing") is None
    garbled = tmp_path / "memory.peak"
    garbled.write_text("max\n")
    assert memory_peak_mib(garbled) is None


def test_the_peak_is_logged_in_mib(tmp_path: Path) -> None:
    peak = tmp_path / "memory.peak"
    peak.write_text("805306368\n")
    log = _Log()
    context: Any = SimpleNamespace(log=log)

    log_memory_peak(context, peak, tmp_path / "missing-events")

    assert log.lines[0] == "memory peak of the run's container: 768 MiB"


def test_a_peak_the_kernel_does_not_report_is_logged_as_such(tmp_path: Path) -> None:
    log = _Log()
    context: Any = SimpleNamespace(log=log)

    log_memory_peak(context, tmp_path / "missing", tmp_path / "missing-events")

    assert log.lines[0] == "memory peak of the run's container: not reported by the kernel"
    assert log.lines[1].endswith("container limit events not reported by the kernel")


def test_the_memory_events_are_read_from_the_cgroup(tmp_path: Path) -> None:
    events = tmp_path / "memory.events"
    events.write_text("low 0\nhigh 0\nmax 12\noom 0\noom_kill 0\noom_group_kill 0\n")
    assert memory_events(events) == {
        "low": 0,
        "high": 0,
        "max": 12,
        "oom": 0,
        "oom_kill": 0,
        "oom_group_kill": 0,
    }
    assert memory_events(tmp_path / "missing") is None


def test_the_largest_finished_subprocess_is_measured() -> None:
    """A child that holds 64 MiB raises the subprocess peak to at least that."""
    subprocess.run(
        [sys.executable, "-c", "b = bytearray(64 * 2**20); b[::4096] = b'x' * len(b[::4096])"],
        check=True,
    )
    own, largest_subprocess = resident_peaks_mib()
    assert own > 0
    assert largest_subprocess >= 64


def test_the_breakdown_line_names_the_limit_events(tmp_path: Path) -> None:
    events = tmp_path / "memory.events"
    events.write_text("max 3\noom_kill 0\n")
    log = _Log()
    context: Any = SimpleNamespace(log=log)

    log_memory_peak(context, tmp_path / "missing", events)

    assert log.lines[1].startswith("resident memory peak: this process ")
    assert log.lines[1].endswith("container limit reached 3 times, OOM kills 0")
