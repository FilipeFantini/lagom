"""The container's memory peak, logged by the steps of a run (docs/data.md, Memory of a run)."""

from pathlib import Path

from dagster import AssetExecutionContext, OpExecutionContext

# The container's peak memory, from its cgroup (v2): the run's process and
# every command it started, as the kernel counted them against the limit. A
# run's Pod is gone an hour after it ends, and `kubectl top` (a sample a
# minute) misses short spikes: the run's own log keeps the number.
CGROUP_MEMORY_PEAK = Path("/sys/fs/cgroup/memory.peak")


def memory_peak_mib(path: Path = CGROUP_MEMORY_PEAK) -> float | None:
    """The container's peak memory in MiB, or None where the kernel does not report it.

    A measurement, not data: a kernel without the file (cgroup v1, or older
    than 5.19) gives None and the log says so; nothing is published from it.
    """
    try:
        return int(path.read_text()) / 2**20
    except (OSError, ValueError):
        return None


def log_memory_peak(
    context: AssetExecutionContext | OpExecutionContext, path: Path = CGROUP_MEMORY_PEAK
) -> None:
    """The container's peak so far: after each step, so each one's cost is visible."""
    peak = memory_peak_mib(path)
    context.log.info(
        "memory peak of the run's container: "
        + (f"{peak:.0f} MiB" if peak is not None else "not reported by the kernel")
    )
