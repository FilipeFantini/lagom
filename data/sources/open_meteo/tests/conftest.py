"""Shared test setup. HTTP is mocked from recorded fixtures: no test reaches the live API.

The fixtures in tests/fixtures are responses recorded from the four Open-Meteo APIs on
2026-11-28, by this pipeline's own requests, for two cities (see cities.csv there):
Delhi (in the dev subset) and Madrid. Nothing is edited except the length: every array of
`hourly` is cut to its first 48 hours (live forecasts, one request per city with
`forecast_days` 2 in the test config) or 96 hours (history, from 2026-11-14), and the
file is rewritten without whitespace. Malformed responses are built in the tests by
changing a loaded fixture. The Previous Runs fixtures were recorded with the leads 1 to 7
the pipeline then asked for as well; when it stopped asking (2026-12-13), their
`*_previous_day<n>` arrays were removed, and the 17 arrays left are as recorded.

History fixtures start on 2026-11-14 and hold four days. The history responder cuts the
window a request asks for out of them, and fails the test if the request lies outside.
"""

import json
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import dlt
import duckdb
import pytest
import requests_mock as rm
import yaml
from dlt.common.destination import Destination

import pipeline

FIXTURES = Path(__file__).parent / "fixtures"
CITIES_FIXTURE = FIXTURES / "cities.csv"
# Inside the hour of the live fixtures (2026-11-28T20:29Z) and a day after midnight UTC.
NOW = datetime(2026, 11, 28, 20, 45, 30, tzinfo=UTC)
HISTORY_FIRST_DAY = date(2026, 11, 14)
HISTORY_LAST_DAY = date(2026, 11, 17)
SINCE = HISTORY_FIRST_DAY
UNTIL = HISTORY_LAST_DAY
LATITUDES = {"28.65195": "delhi", "40.4165": "madrid"}
HOSTS = {
    "api.open-meteo.com": "forecast",
    "air-quality-api.open-meteo.com": "air_quality",
    "previous-runs-api.open-meteo.com": "previous_runs",
    "archive-api.open-meteo.com": "era5",
}
TABLES = (
    "open_meteo_cities",
    "open_meteo_forecast",
    "open_meteo_air_quality",
    "open_meteo_previous_runs",
    "open_meteo_era5",
)


def load_fixture(name: str) -> dict[str, Any]:
    body: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text())
    return body


@pytest.fixture(autouse=True)
def isolated_dlt_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep pipeline state (the history progress) inside the test's own directory."""
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt"))
    monkeypatch.setenv("RUNTIME__DLTHUB_TELEMETRY", "false")


@pytest.fixture
def destination(tmp_path: Path) -> Destination[Any, Any]:
    return dlt.destinations.duckdb(str(tmp_path / "warehouse.duckdb"))


@pytest.fixture
def make_config(tmp_path: Path) -> Callable[..., Path]:
    """source.yaml with short windows, no minimum window, no retry waits, and a test's edits."""

    def build(**changes: Any) -> Path:
        raw = yaml.safe_load(pipeline.CONFIG_PATH.read_text())
        raw["resources"]["forecast"]["forecast_days"] = 2
        raw["resources"]["air_quality"]["forecast_days"] = 2
        raw["history"]["chunk_days"] = 2
        # The recorded windows are a few days long; the rule has tests of its own.
        raw["history"]["min_days"] = 1
        raw["http"]["backoff_seconds"] = 0
        for dotted, value in changes.items():
            node = raw
            *parents, leaf = dotted.split("__")
            for key in parents:
                node = node[key]
            node[leaf] = value
        path = tmp_path / "source.yaml"
        path.write_text(yaml.safe_dump(raw))
        return path

    return build


@pytest.fixture
def config_path(make_config: Callable[..., Path]) -> Path:
    return make_config()


def _window(body: dict[str, Any], params: dict[str, str]) -> dict[str, Any]:
    """The hours a history request asks for, cut out of a fixture that starts at 2026-11-14."""
    first = date.fromisoformat(params["start_date"])
    last = date.fromisoformat(params["end_date"])
    assert HISTORY_FIRST_DAY <= first <= last <= HISTORY_LAST_DAY, f"outside the fixtures: {params}"
    begin = (first - HISTORY_FIRST_DAY).days * 24
    end = begin + ((last - first).days + 1) * 24
    cut = dict(body)
    cut["hourly"] = {name: values[begin:end] for name, values in body["hourly"].items()}
    return cut


@pytest.fixture
def serve(requests_mock: rm.Mocker) -> Callable[..., None]:
    """Answer every Open-Meteo URL from the fixtures; `change` edits a body before it is sent.

    A request for a city or host without a fixture raises, which fails the test.
    """

    def register(
        change: Callable[[str, str, dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        def respond(request: Any, context: Any) -> dict[str, Any]:
            url = urlparse(request.url)
            params = {k: v[0] for k, v in parse_qs(url.query).items()}
            resource = HOSTS[url.hostname or ""]
            city = LATITUDES[params["latitude"]]
            if "start_date" in params:
                name = "air_quality_history" if resource == "air_quality" else resource
                body = _window(load_fixture(f"{name}_{city}"), params)
            else:
                name = "air_quality_live" if resource == "air_quality" else resource
                body = load_fixture(f"{name}_{city}")
            return change(resource, city, body) if change else body

        requests_mock.get(rm.ANY, json=respond)

    return register


@pytest.fixture
def sent(requests_mock: rm.Mocker) -> Callable[[], list[dict[str, str]]]:
    """The query parameters of every request made so far, with its host, exactly as sent."""

    def history() -> list[dict[str, str]]:
        return [
            {
                "host": urlparse(r.url).hostname or "",
                **{k: v[0] for k, v in parse_qs(urlparse(r.url).query).items()},
            }
            for r in requests_mock.request_history
        ]

    return history


def count(destination: Destination[Any, Any], table: str) -> int:
    path = destination.config_params["credentials"]
    with duckdb.connect(str(path), read_only=True) as connection:
        return int(connection.execute(f"select count(*) from bronze.{table}").fetchone()[0])  # type: ignore[index]


def query(destination: Destination[Any, Any], sql: str) -> list[tuple[Any, ...]]:
    path = destination.config_params["credentials"]
    with duckdb.connect(str(path), read_only=True) as connection:
        return connection.execute(sql).fetchall()


def counts(destination: Destination[Any, Any]) -> dict[str, int]:
    """Rows in each table that exists; a table never written is missing, not zero."""
    present = {
        name
        for (name,) in query(
            destination,
            "select table_name from information_schema.tables where table_schema = 'bronze'",
        )
    }
    return {table: count(destination, table) for table in TABLES if table in present}


def no_sleep(seconds: float) -> None:
    """Stands in for time.sleep, so no test waits for the pacer."""
