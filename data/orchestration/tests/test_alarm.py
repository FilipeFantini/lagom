"""The alarm sensors (ADR-0062): what they send to Telegram, when, and what they never show."""

from datetime import UTC, datetime

import pytest
import requests
import requests_mock
from dagster import (
    DagsterInstance,
    DefaultSensorStatus,
    RunFailureSensorContext,
    build_run_status_sensor_context,
    build_sensor_context,
    define_asset_job,
    job,
    op,
)

from lagom_orchestration import alarm, telegram

# Placeholders: a bot token's shape, never a real one.
TOKEN = "123456:test-token_ABC"
CHAT = "42"
URL = f"https://api.telegram.org/bot{TOKEN}/sendMessage"

USGS = define_asset_job("usgs", selection="*")


@op
def fine() -> None:
    pass


@job(name="usgs")
def succeeds() -> None:
    fine()


@op
def boom() -> None:
    raise ValueError("the load failed: unexpected field")


@op
def boom_long() -> None:
    raise ValueError("x" * 50_000 + " the real cause")


@job
def explodes() -> None:
    boom()


@job(name="dashboards")
def render_explodes() -> None:
    boom()


@job
def explodes_long() -> None:
    boom_long()


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retries do not wait in tests."""
    monkeypatch.setattr(telegram.time, "sleep", lambda _: None)


@pytest.fixture
def sensors():  # type: ignore[no-untyped-def]
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(telegram.TOKEN_VAR, TOKEN)
        patch.setenv(telegram.CHAT_VAR, CHAT)
        return {s.name: s for s in alarm.build_alarm_sensors([USGS])}


def failed_context(failing_job=explodes) -> RunFailureSensorContext:  # type: ignore[no-untyped-def]
    instance = DagsterInstance.ephemeral()
    result = failing_job.execute_in_process(instance=instance, raise_on_error=False)
    assert not result.success
    context = build_run_status_sensor_context(
        sensor_name="run_failure_alarm",
        dagster_instance=instance,
        dagster_run=result.dagster_run,
        dagster_event=result.get_run_failure_event(),
    )
    return context.for_run_failure()


def sent_text(mock: requests_mock.Mocker) -> str:
    return str(mock.last_request.json()["text"])


def test_both_sensors_run_by_default(sensors) -> None:  # type: ignore[no-untyped-def]
    # A sensor that is off sends nothing, and the alarm would be silent.
    assert set(sensors) == {"run_failure_alarm", "daily_run_summary"}
    for sensor in sensors.values():
        assert sensor.default_status == DefaultSensorStatus.RUNNING


@pytest.mark.parametrize("missing", [telegram.TOKEN_VAR, telegram.CHAT_VAR])
def test_the_code_location_does_not_load_without_the_bots_credentials(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    monkeypatch.setenv(telegram.TOKEN_VAR, TOKEN)
    monkeypatch.setenv(telegram.CHAT_VAR, CHAT)
    monkeypatch.delenv(missing)
    with pytest.raises(RuntimeError, match=missing):
        alarm.build_alarm_sensors([USGS])


def test_the_failure_sensor_watches_every_job_in_this_location(sensors) -> None:  # type: ignore[no-untyped-def]
    # No job filter: a failed lake_maintenance run must raise the alarm too.
    failure = sensors["run_failure_alarm"]
    assert not failure._monitored_jobs
    assert not failure._monitor_all_code_locations


def test_a_failure_messages_the_job_the_run_and_the_error(sensors) -> None:  # type: ignore[no-untyped-def]
    context = failed_context()
    with requests_mock.Mocker() as mock:
        mock.post(URL, json={"ok": True})
        sensors["run_failure_alarm"](context)
    assert mock.call_count == 1
    assert mock.last_request.json()["chat_id"] == CHAT
    text = sent_text(mock)
    assert text.startswith("Lagom: a run failed")
    assert "job: explodes" in text
    assert f"run: {context.dagster_run.run_id}" in text
    assert "ValueError: the load failed: unexpected field" in text


def test_a_failed_dashboards_run_raises_the_alarm_like_a_failed_pipeline(sensors) -> None:  # type: ignore[no-untyped-def]
    """The failure sensor has no job filter, so the render needs no sensor of its own."""
    with requests_mock.Mocker() as mock:
        mock.post(URL, json={"ok": True})
        sensors["run_failure_alarm"](failed_context(render_explodes))
    assert "job: dashboards" in sent_text(mock)


def test_a_huge_failure_fits_one_message_and_keeps_the_cause(sensors) -> None:  # type: ignore[no-untyped-def]
    with requests_mock.Mocker() as mock:
        mock.post(URL, json={"ok": True})
        sensors["run_failure_alarm"](failed_context(explodes_long))
    text = sent_text(mock)
    assert len(text) <= telegram.MAX_CHARS
    assert "job: explodes_long" in text
    assert "the real cause" in text


def test_a_sensor_tick_fails_when_telegram_is_unreachable(sensors) -> None:  # type: ignore[no-untyped-def]
    # A failed tick shows in Dagster's UI; it is the trace of an alarm not sent.
    context = failed_context()
    with requests_mock.Mocker() as mock:
        mock.post(URL, exc=requests.ConnectionError(f"cannot reach {URL}"))
        with pytest.raises(RuntimeError) as raised:
            sensors["run_failure_alarm"](context)
    assert TOKEN not in str(raised.value)


def test_the_failure_text_drops_a_catalog_password(sensors) -> None:  # type: ignore[no-untyped-def]
    @op
    def boom_secret() -> None:
        raise ValueError(
            "IO Error: Unable to connect to Postgres at "
            '"postgresql://lagom:s3cret-password@postgres-rw:5432/lagom"'
        )

    @job
    def explodes_secret() -> None:
        boom_secret()

    with requests_mock.Mocker() as mock:
        mock.post(URL, json={"ok": True})
        sensors["run_failure_alarm"](failed_context(explodes_secret))
    text = sent_text(mock)
    assert "s3cret-password" not in text
    assert "postgres-rw" in text
    assert "ValueError" in text


def test_redact_secrets_leaves_an_ordinary_error_alone() -> None:
    from lagom_orchestration.redact import redact_secrets

    assert redact_secrets("disk full") == "disk full"
    raw = "CREATE SECRET r2 (KEY_ID 'AKIAtestkey', SECRET 'supersecretvalue')"
    cleaned = redact_secrets(raw)
    assert "AKIAtestkey" not in cleaned and "supersecretvalue" not in cleaned
    keyword = redact_secrets("connect password=s3cret host=localhost")
    assert "s3cret" not in keyword and "localhost" in keyword


class _Clock:
    """`datetime` in alarm.py, frozen at a given UTC time."""

    def __init__(self, at: datetime) -> None:
        self.at = at

    def now(self, tz=None):  # type: ignore[no-untyped-def]
        return self.at

    def fromtimestamp(self, value, tz=None):  # type: ignore[no-untyped-def]
        return datetime.fromtimestamp(value, tz)


def summary_tick(sensors, instance, at: datetime, cursor=None, monkeypatch=None):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(alarm, "datetime", _Clock(at))
    context = build_sensor_context(instance=instance, cursor=cursor)
    result = sensors["daily_run_summary"](context)
    return result, context


def test_the_summary_waits_for_its_hour(sensors, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    instance = DagsterInstance.ephemeral()
    with requests_mock.Mocker() as mock:
        early = datetime(2026, 12, 16, alarm.SUMMARY_HOUR - 1, 59, tzinfo=UTC)
        result, _ = summary_tick(sensors, instance, early, monkeypatch=monkeypatch)
    assert mock.call_count == 0
    assert "after" in result.skip_message


def test_the_summary_is_sent_once_a_day_with_each_jobs_runs(sensors, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    instance = DagsterInstance.ephemeral()
    assert succeeds.execute_in_process(instance=instance).success
    # Not cut to the second: after the summary's hour `late` is the clock itself, and the run
    # above ended within the current second, so a cut `late` could fall before its end.
    late = datetime.now(UTC)
    if late.hour < alarm.SUMMARY_HOUR:
        late = late.replace(hour=alarm.SUMMARY_HOUR)
    with requests_mock.Mocker() as mock:
        mock.post(URL, json={"ok": True})
        _, context = summary_tick(sensors, instance, late, monkeypatch=monkeypatch)
        assert mock.call_count == 1
        text = sent_text(mock)
        assert "ok usgs: 1 ok, 0 failed" in text
        assert context.cursor == late.date().isoformat()
        # The same day again: no second message.
        result, _ = summary_tick(
            sensors, instance, late, cursor=context.cursor, monkeypatch=monkeypatch
        )
        assert mock.call_count == 1
        assert "was sent" in result.skip_message
