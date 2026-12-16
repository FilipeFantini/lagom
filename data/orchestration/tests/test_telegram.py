"""The Telegram alarm channel (ADR-0062): what it sends, and what it never shows."""

import pytest
import requests
import requests_mock

from lagom_orchestration import telegram

TOKEN = "123456:secret-token_ABC"
CHAT = "42"
URL = f"https://api.telegram.org/bot{TOKEN}/sendMessage"


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(telegram.time, "sleep", lambda _: None)


def test_a_message_reaches_the_chat() -> None:
    with requests_mock.Mocker() as mock:
        mock.post(URL, json={"ok": True}, status_code=200)
        telegram.send_message(TOKEN, CHAT, "the lake failed")
    assert mock.call_count == 1
    body = mock.last_request.json()
    assert body["chat_id"] == "42"
    assert body["text"] == "the lake failed"
    assert body["disable_web_page_preview"] is True


def test_a_failure_then_a_timeout_then_success(monkeypatch: pytest.MonkeyPatch) -> None:
    with requests_mock.Mocker() as mock:
        # Successive responses for the same URL: a response_list, not three
        # registrations, which would overwrite each other.
        mock.post(
            URL,
            response_list=[
                {"status_code": 502},
                {"exc": requests.ConnectTimeout()},
                {"json": {"ok": True}, "status_code": 200},
            ],
        )
        telegram.send_message(TOKEN, CHAT, "the lake failed")
    assert mock.call_count == 3


def test_three_failures_raise_without_the_token() -> None:
    with requests_mock.Mocker() as mock:
        mock.post(URL, exc=requests.ConnectionError(f"cannot reach {URL}"))
        with pytest.raises(RuntimeError) as raised:
            telegram.send_message(TOKEN, CHAT, "the lake failed")
    message = str(raised.value)
    assert "ConnectionError" in message
    assert TOKEN not in message
    assert "secret-token" not in message
    # The exception is raised outside the `except` block, so it chains nothing.
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


def test_the_bot_can_refuse_the_message() -> None:
    with requests_mock.Mocker() as mock:
        mock.post(URL, json={"ok": False}, status_code=200)
        with pytest.raises(RuntimeError, match="refused") as raised:
            telegram.send_message(TOKEN, CHAT, "the lake failed")
    assert str(raised.value).count("refused") == 1


def test_a_redirect_is_not_followed() -> None:
    with requests_mock.Mocker() as mock:
        other = "https://elsewhere.invalid/send"
        mock.post(URL, status_code=302, headers={"Location": other})
        mock.post(other, json={"ok": True}, status_code=200)
        with pytest.raises(RuntimeError):
            telegram.send_message(TOKEN, CHAT, "the lake failed")
    assert [request.url for request in mock.request_history] == [URL] * telegram.ATTEMPTS


def test_a_short_text_is_unchanged() -> None:
    assert telegram.shorten("the lake failed") == "the lake failed"


def test_a_long_text_is_cut_to_the_limit() -> None:
    text = "x" * 10_000
    cut = telegram.shorten(text)
    assert len(cut) == telegram.MAX_CHARS
    assert cut.startswith("x")
    assert cut.endswith("x")
    assert "[... truncated ...]" in cut


def test_the_missing_variables_are_named_without_their_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(telegram.TOKEN_VAR, raising=False)
    monkeypatch.setenv(telegram.CHAT_VAR, CHAT)
    with pytest.raises(RuntimeError, match=telegram.TOKEN_VAR):
        telegram.credentials()

    monkeypatch.setenv(telegram.TOKEN_VAR, TOKEN)
    monkeypatch.delenv(telegram.CHAT_VAR, raising=False)
    with pytest.raises(RuntimeError, match=telegram.CHAT_VAR):
        telegram.credentials()

    monkeypatch.setenv(telegram.TOKEN_VAR, "")
    monkeypatch.setenv(telegram.CHAT_VAR, CHAT)
    with pytest.raises(RuntimeError, match=telegram.TOKEN_VAR):
        telegram.credentials()

    monkeypatch.setenv(telegram.TOKEN_VAR, TOKEN)
    monkeypatch.setenv(telegram.CHAT_VAR, "")
    with pytest.raises(RuntimeError, match=telegram.CHAT_VAR):
        telegram.credentials()


def test_a_value_that_is_not_a_bot_token_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(telegram.TOKEN_VAR, "not-a-token")
    monkeypatch.setenv(telegram.CHAT_VAR, CHAT)
    with pytest.raises(RuntimeError) as raised:
        telegram.credentials()
    assert "not-a-token" not in str(raised.value)


def test_valid_values_come_back_as_they_are(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(telegram.TOKEN_VAR, TOKEN)
    monkeypatch.setenv(telegram.CHAT_VAR, CHAT)
    assert telegram.credentials() == (TOKEN, CHAT)
