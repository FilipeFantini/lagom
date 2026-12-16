"""Dagster raises the alarm through Healthchecks.io (ADR-0033, ADR-0018).

Two sensors, both running in the code server. There is one check per job,
`lagom-<environment>-<job>`, at the project's ping-key URL from
`HEALTHCHECKS_PING_URL`:

- after each successful run of a monitored job, a ping to that job's check:
  a missing ping is the alarm for "nothing runs";
- after any failed run in this code location, a call to that job's check's
  `/fail` with the job, the run ID and the error, so the e-mail says why.

The ping URL is a secret: whoever has it can silence the alarm. It is read
from `HEALTHCHECKS_PING_URL` when the code location loads, and nothing here prints it,
logs it, or puts it in an exception message. It must be https. A redirect is
not followed: the check answers directly, and following one would send the
body to whatever host answered.

The failure body is the job, the run and the error, with credentials removed.
DuckDB repeats the catalog URI, password included, when the lake fails to
attach; that text would otherwise be stored by Healthchecks.io and e-mailed.
"""

import os
import time
from collections.abc import Sequence
from urllib.parse import urlparse

import requests
from dagster import (
    DagsterRunStatus,
    DefaultSensorStatus,
    JobDefinition,
    RunFailureSensorContext,
    RunStatusSensorContext,
    SensorDefinition,
    run_failure_sensor,
    run_status_sensor,
)

# define_asset_job returns this type; dagster does not export it at the top level.
from dagster._core.definitions.unresolved_asset_job_definition import UnresolvedAssetJobDefinition

from lagom_orchestration.environment import environment_name
from lagom_orchestration.redact import redact_secrets

# Any job a sensor can watch: an asset job before resolution, a job definition after.
JobLike = UnresolvedAssetJobDefinition | JobDefinition

# The project's ping-key URL, https://hc-ping.com/<ping-key>; a secret.
PING_URL_VAR = "HEALTHCHECKS_PING_URL"

ATTEMPTS = 3
TIMEOUT_SECONDS = 10
RETRY_DELAY_SECONDS = 2

# Healthchecks.io documents that it stores the first 100 kB of a ping's body
# and ignores the rest (https://healthchecks.io/docs/http_api/, read
# 2026-11-07; the response header Ping-Body-Limit says 100000). The cap is a
# tenth of that: an e-mail is read by a person, and the start of the error and
# the end of a traceback are what they need.
MAX_BODY_BYTES = 10_000
TRUNCATION_MARK = "\n[... truncated ...]\n"


def _secret_https_url(var: str) -> str:
    """The https URL in the environment variable `var`, or an error that does not name its value.

    Only https, with a host and no userinfo. The value itself is never part of
    the message: a file or http URL would be a place to send the failure body.
    """
    url = os.environ.get(var)
    if not url:
        raise RuntimeError(
            f"environment variable {var} is not set or is empty: "
            "the code location cannot raise the alarm (ADR-0033)"
        )
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise RuntimeError(
            f"environment variable {var} must be an https URL "
            "with a host and no userinfo; the value is not shown"
        )
    return url


def ping_base_url() -> str:
    """The project's ping-key URL without a trailing "/", or an error that
    does not name its value."""
    return _secret_https_url(PING_URL_VAR).rstrip("/")


def check_slug(environment: str, job_name: str) -> str:
    """The check of a job in an environment: `lagom-<environment>-<job>`, as
    created in Healthchecks.io."""
    return f"lagom-{environment}-{job_name}"


def check_url(base: str, environment: str, job_name: str, *, failed: bool = False) -> str:
    """The URL that pings a job's check, or reports its failure with `failed=True`."""
    url = f"{base}/{check_slug(environment, job_name)}"
    return f"{url}/fail" if failed else url


def send(url: str, body: str) -> None:
    """POST a plain-text body to `url`; raise once `ATTEMPTS` have failed.

    The exception of a failed request carries the URL in its text, so it is
    never chained or printed: the last failure is reduced to its class name or
    its HTTP status, and raised outside the `except` block.
    """
    reason = ""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            response = requests.post(
                url,
                data=body.encode("utf-8"),
                headers={"Content-Type": "text/plain; charset=utf-8"},
                timeout=TIMEOUT_SECONDS,
                allow_redirects=False,
            )
        except requests.RequestException as error:
            reason = type(error).__name__
        else:
            # 2xx only. response.ok is also true for a redirect, and a redirect
            # is not followed: the body would go to the Location host.
            if 200 <= response.status_code < 300:
                return
            reason = f"HTTP {response.status_code}"
        if attempt < ATTEMPTS:
            time.sleep(RETRY_DELAY_SECONDS)
    raise RuntimeError(f"Healthchecks.io was not reached after {ATTEMPTS} attempts: {reason}")


def truncate(text: str, limit: int = MAX_BODY_BYTES) -> str:
    """Keep the first and the last of `text` within `limit` bytes of UTF-8.

    The head holds the job and the run ID, the tail holds the exception a
    traceback ends with; the middle goes.
    """
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    mark = TRUNCATION_MARK.encode("utf-8")
    head = (limit - len(mark)) // 2
    tail = limit - len(mark) - head
    # `ignore` drops a multi-byte character cut in half.
    return (
        raw[:head].decode("utf-8", errors="ignore")
        + TRUNCATION_MARK
        + raw[len(raw) - tail :].decode("utf-8", errors="ignore")
    )


def failure_report(context: RunFailureSensorContext) -> str:
    """What the e-mail says: the job, the run ID, and why the run failed."""
    run = context.dagster_run
    lines = [
        f"job: {run.job_name}",
        f"run: {run.run_id}",
        f"message: {context.failure_event.message}",
    ]
    for event in context.get_step_failure_events():
        error = event.step_failure_data.error
        if error is not None:
            lines.append(f"step {event.step_key} failed:\n{error.to_string()}")
    return truncate(redact_secrets("\n".join(lines)))


def build_alarm_sensors(jobs: Sequence[JobLike]) -> list[SensorDefinition]:
    """The two sensors. They read HEALTHCHECKS_PING_URL and LAGOM_ENVIRONMENT
    now: a code location without either does not load."""
    base = ping_base_url()
    environment = environment_name()

    @run_status_sensor(
        name="run_success_ping",
        run_status=DagsterRunStatus.SUCCESS,
        monitored_jobs=list(jobs),
        default_status=DefaultSensorStatus.RUNNING,
    )
    def run_success_ping(context: RunStatusSensorContext) -> None:
        run = context.dagster_run
        send(
            check_url(base, environment, run.job_name),
            f"job: {run.job_name}\nrun: {run.run_id}\nsucceeded",
        )

    @run_failure_sensor(name="run_failure_alarm", default_status=DefaultSensorStatus.RUNNING)
    def run_failure_alarm(context: RunFailureSensorContext) -> None:
        run = context.dagster_run
        send(check_url(base, environment, run.job_name, failed=True), failure_report(context))

    return [run_success_ping, run_failure_alarm]
