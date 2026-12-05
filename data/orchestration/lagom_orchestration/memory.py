"""The container's memory peak, logged by the steps of a run (docs/data.md, Memory of a run)."""

import resource
import sys
from pathlib import Path

from dagster import AssetExecutionContext, OpExecutionContext

# The container's peak memory, from its cgroup (v2): the run's process and
# every command it started, as the kernel counted them against the limit. A
# run's Pod is gone an hour after it ends, and `kubectl top` (a sample a
# minute) misses short spikes: the run's own log keeps the number.
CGROUP_MEMORY_PEAK = Path("/sys/fs/cgroup/memory.peak")

# How often the container reached its limit (`max`) and how often the kernel killed a
# process for it (`oom_kill`). The cgroup's peak also counts the page cache, which the
# kernel takes back before it kills anything: a peak at the limit with `max` above zero
# and no kill means the cache was reclaimed, not that the processes ran out of memory.
CGROUP_MEMORY_EVENTS = Path("/sys/fs/cgroup/memory.events")


def memory_peak_mib(path: Path = CGROUP_MEMORY_PEAK) -> float | None:
    """The container's peak memory in MiB, or None where the kernel does not report it.

    A measurement, not data: a kernel without the file (cgroup v1, or older
    than 5.19) gives None and the log says so; nothing is published from it.
    """
    try:
        return int(path.read_text()) / 2**20
    except (OSError, ValueError):
        return None


def memory_events(path: Path = CGROUP_MEMORY_EVENTS) -> dict[str, int] | None:
    """The cgroup's memory event counters, or None where the kernel does not report them."""
    try:
        return {
            name: int(count)
            for name, count in (line.split() for line in path.read_text().splitlines())
        }
    except (OSError, ValueError):
        return None


def _max_rss_mib(who: int) -> float:
    # ru_maxrss is in KiB on Linux and in bytes on macOS.
    peak = resource.getrusage(who).ru_maxrss
    return peak / 2**20 if sys.platform == "darwin" else peak / 2**10


def resident_peaks_mib() -> tuple[float, float]:
    """The resident memory peaks of this process and of its largest finished subprocess.

    Resident memory is what the processes hold, without the page cache. dbt runs as a
    subprocess the step waits for, so after the dbt step the second number is dbt's peak
    (DuckDB included). A subprocess still running is not counted. It is an upper bound:
    the kernel carries the parent's peak into a child started with vfork (Python's
    subprocess), so it is never below this process's peak when dbt started.
    """
    return _max_rss_mib(resource.RUSAGE_SELF), _max_rss_mib(resource.RUSAGE_CHILDREN)


def log_memory_peak(
    context: AssetExecutionContext | OpExecutionContext,
    path: Path = CGROUP_MEMORY_PEAK,
    events_path: Path = CGROUP_MEMORY_EVENTS,
) -> None:
    """The container's peak so far, after each step, so each one's cost is visible.

    A second line splits it: the processes' own resident peaks, and how often the
    container reached its limit.
    """
    peak = memory_peak_mib(path)
    context.log.info(
        "memory peak of the run's container: "
        + (f"{peak:.0f} MiB" if peak is not None else "not reported by the kernel")
    )
    own, largest_subprocess = resident_peaks_mib()
    events = memory_events(events_path)
    limit = (
        f"reached {events.get('max', 0)} times, OOM kills {events.get('oom_kill', 0)}"
        if events is not None
        else "events not reported by the kernel"
    )
    context.log.info(
        f"resident memory peak: this process {own:.0f} MiB, "
        f"largest finished subprocess {largest_subprocess:.0f} MiB; container limit {limit}"
    )
