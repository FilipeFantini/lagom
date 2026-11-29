"""The memory peak a run's steps log, read from the container's cgroup."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from lagom_orchestration.memory import log_memory_peak, memory_peak_mib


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

    log_memory_peak(context, peak)

    assert log.lines == ["memory peak of the run's container: 768 MiB"]


def test_a_peak_the_kernel_does_not_report_is_logged_as_such(tmp_path: Path) -> None:
    log = _Log()
    context: Any = SimpleNamespace(log=log)

    log_memory_peak(context, tmp_path / "missing")

    assert log.lines == ["memory peak of the run's container: not reported by the kernel"]
