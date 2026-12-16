"""Telegram carries the alarms to the operator's chat (ADR-0062).

The bot token is a secret: it sits in the API URL, so nothing here prints it,
logs it, or chains an exception that could carry it. A failed request is
reduced to its class name or its HTTP status, and the final error is raised
outside any `except` block.

The message is plain text, with no parse mode: no value needs escaping, and
the only text Telegram receives is the alarm itself.
"""

import os
import re
import time

import requests

TOKEN_VAR = "TELEGRAM_BOT_TOKEN"
CHAT_VAR = "TELEGRAM_CHAT_ID"

ATTEMPTS = 3
TIMEOUT_SECONDS = 10
RETRY_DELAY_SECONDS = 2

# Telegram refuses a message over 4096 characters, so the cap leaves room for
# the truncation marker added when the text does not fit.
MAX_CHARS = 4000

# A bot token is "<numeric id>:<key>", where the key uses letters, digits,
# hyphens and underscores (https://core.telegram.org/bots, read 2026-11-08).
TOKEN_PATTERN = re.compile(r"^\d+:[A-Za-z0-9_-]+$")

TRUNCATION_MARK = "\n[... truncated ...]\n"


def credentials() -> tuple[str, str]:
    """The bot token and the chat ID, or errors that do not name their values."""
    token = os.environ.get(TOKEN_VAR)
    chat_id = os.environ.get(CHAT_VAR)
    if not token:
        raise RuntimeError(
            f"environment variable {TOKEN_VAR} is not set or is empty: "
            "Dagster cannot message the operator (ADR-0062)"
        )
    if not chat_id:
        raise RuntimeError(
            f"environment variable {CHAT_VAR} is not set or is empty: "
            "Dagster cannot message the operator (ADR-0062)"
        )
    if not TOKEN_PATTERN.match(token):
        raise RuntimeError(
            f"environment variable {TOKEN_VAR} is not a bot token; the value is not shown"
        )
    return token, chat_id


def shorten(text: str, limit: int = MAX_CHARS) -> str:
    """Keep the first and the last half of `text` within `limit` characters.

    The head holds the beginning of the error, the tail the end of the
    traceback: those two are what a person reads on a phone.
    """
    if len(text) <= limit:
        return text
    head = (limit - len(TRUNCATION_MARK)) // 2
    tail = limit - len(TRUNCATION_MARK) - head
    return text[:head] + TRUNCATION_MARK + text[-tail:]


def send_message(token: str, chat_id: str, text: str) -> None:
    """POST the message to the bot's `sendMessage`; raise once `ATTEMPTS` failed.

    The exception of a failed request carries the URL — token included — in its
    text, so it is never chained or printed: the last failure is reduced to its
    class name, its HTTP status, or Telegram's refusal, and raised outside the
    `except` block. A redirect is not followed: the bot answers directly.
    """
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    reason = ""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            response = requests.post(
                url,
                json={
                    "chat_id": chat_id,
                    "text": shorten(text),
                    "disable_web_page_preview": True,
                },
                timeout=TIMEOUT_SECONDS,
                allow_redirects=False,
            )
        except requests.RequestException as error:
            reason = type(error).__name__
        else:
            # 2xx only, and the body must confirm the message: response.ok is
            # also true for a redirect, and a redirect is not followed.
            if 200 <= response.status_code < 300:
                if response.json().get("ok") is True:
                    return
                reason = "Telegram refused the message"
            else:
                reason = f"HTTP {response.status_code}"
        if attempt < ATTEMPTS:
            time.sleep(RETRY_DELAY_SECONDS)
    raise RuntimeError(f"Telegram was not reached after {ATTEMPTS} attempts: {reason}")
