"""Open-Meteo ingestion.

Loads the city list and four Open-Meteo resources into bronze with dlt. Two kinds
of run share the same code: a *live* run asks for the newest forecasts, and a
*history* run walks a window of past days in requests of at most 14 days, per city,
and remembers in dlt's state how far each (resource, city) has got. All time
arithmetic takes `now` as a parameter; only the command-line entry point at the
bottom reads the clock.
"""

import argparse
import csv
import logging
import math
import re
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast

import dlt
import yaml
from dlt.common.destination import Destination
from dlt.extract.source import DltSource
from dlt.pipeline.exceptions import PipelineStepFailed
from dlt.sources.helpers import requests

CONFIG_PATH = Path(__file__).with_name("source.yaml")
CITIES_PATH = Path(__file__).parents[1] / "cities.csv"
SOURCE_NAME = "open_meteo"
RESOURCE_NAME = "open_meteo"
CITIES_RESOURCE_NAME = "cities"
LIVE_RESOURCES = ("forecast", "air_quality")
HISTORY_RESOURCES = ("previous_runs", "air_quality", "era5")
Subset = Literal["all", "dev"]
CONTINENTS = frozenset({"Africa", "Asia", "Europe", "North America", "Oceania", "South America"})
# The 30 classes of the legend of Beck et al. (2023), the source of the `koppen_class` column.
KOPPEN_CLASSES = frozenset(
    "Af Am Aw BWh BWk BSh BSk Csa Csb Csc Cwa Cwb Cwc Cfa Cfb Cfc Dsa Dsb Dsc Dsd "
    "Dwa Dwb Dwc Dwd Dfa Dfb Dfc Dfd ET EF".split()
)
CITY_COLUMNS = (
    "city_id",
    "name",
    "country_code",
    "continent",
    "latitude",
    "longitude",
    "elevation_m",
    "timezone",
    "population",
    "koppen_class",
    "in_dev",
    "selection_note",
)
# Tolerance when comparing a sum of fractional weights with a budget.
_EPSILON = 1e-9

logger = logging.getLogger(SOURCE_NAME)


class ConfigError(Exception):
    """source.yaml or cities.csv is missing, malformed, or lacks a required key."""


class OpenMeteoError(RuntimeError):
    """A request failed, or a response is not what the API documents."""


class HistoryStateError(RuntimeError):
    """The stored history progress cannot be continued by this invocation."""


# The Dagster run tag that restarts the history (data/sources/open_meteo/assets, RESTART_TAG),
# named here so a refused run says how to restart.
RESTART_TAG = "lagom/open-meteo-restart"


# --------------------------------------------------------------------------- config


@dataclass(frozen=True)
class HttpSettings:
    request_timeout_seconds: float
    max_attempts: int
    backoff_seconds: float
    max_retry_delay_seconds: float
    max_weighted_calls_per_minute: float


@dataclass(frozen=True)
class HistorySettings:
    since: date
    chunk_days: int
    min_days: int
    batch_weighted_calls: float
    era5_delay_days: int


@dataclass(frozen=True)
class Endpoint:
    name: str
    table: str
    url: str
    variables: tuple[str, ...]
    primary_key: tuple[str, ...]
    required_variable: str
    forecast_days: int | None = None


@dataclass(frozen=True)
class Settings:
    dataset_name: str
    timezone: str
    http: HttpSettings
    history: HistorySettings
    endpoints: dict[str, Endpoint]
    cities_table: str


def _require(mapping: Any, key: str, where: str) -> Any:
    if not isinstance(mapping, dict) or key not in mapping:
        raise ConfigError(f"{where}: missing required key '{key}'")
    return mapping[key]


def _positive_number(value: Any, where: str, *, integer: bool = False) -> Any:
    ok = isinstance(value, int) if integer else isinstance(value, int | float)
    if not ok or isinstance(value, bool) or value <= 0:
        kind = "integer" if integer else "number"
        raise ConfigError(f"{where}: must be a positive {kind}, got {value!r}")
    return value


def _names(value: Any, where: str) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(name, str) for name in value)
        or len(set(value)) != len(value)
    ):
        raise ConfigError(f"{where}: must be a non-empty list of distinct names, got {value!r}")
    return tuple(value)


def load_config(path: Path) -> Settings:
    """Read source.yaml and validate it; every threshold and URL comes from here."""
    try:
        raw = yaml.safe_load(path.read_text())
    except yaml.YAMLError as err:
        raise ConfigError(f"{path}: invalid YAML: {err}") from err

    ingestion = _require(raw, "ingestion", str(path))
    http = _require(raw, "http", str(path))
    history = _require(raw, "history", str(path))
    since = _require(history, "since", "history")
    if not isinstance(since, date) or isinstance(since, datetime):
        raise ConfigError(f"history.since: must be a date such as 2024-02-01, got {since!r}")
    chunk_days = _positive_number(
        _require(history, "chunk_days", "history"), "history.chunk_days", integer=True
    )
    if chunk_days > 14:
        raise ConfigError(
            f"history.chunk_days: at most 14 (longer requests cost more), got {chunk_days}"
        )
    min_days = _positive_number(
        _require(history, "min_days", "history"), "history.min_days", integer=True
    )
    backoff = _require(http, "backoff_seconds", "http")
    if not isinstance(backoff, int | float) or isinstance(backoff, bool) or backoff < 0:
        raise ConfigError(f"http.backoff_seconds: must be a number >= 0, got {backoff!r}")

    weather = _names(_require(raw, "weather_variables", str(path)), "weather_variables")
    air_quality = _names(_require(raw, "air_quality_variables", str(path)), "air_quality_variables")

    resources = _require(raw, "resources", str(path))
    endpoints: dict[str, Endpoint] = {}
    for name in ("forecast", "air_quality", "previous_runs", "era5"):
        spec = _require(resources, name, "resources")
        where = f"resources.{name}"
        variables = air_quality if name == "air_quality" else weather
        excluded = spec.get("exclude_variables", [])
        if not set(excluded) <= set(variables):
            raise ConfigError(f"{where}.exclude_variables: not among the variables: {excluded}")
        variables = tuple(v for v in variables if v not in excluded)
        required = _require(spec, "required_variable", where)
        if required not in variables:
            raise ConfigError(f"{where}.required_variable: '{required}' is not requested")
        forecast_days = spec.get("forecast_days")
        if name in LIVE_RESOURCES:
            forecast_days = _positive_number(forecast_days, f"{where}.forecast_days", integer=True)
        endpoints[name] = Endpoint(
            name=name,
            table=str(_require(spec, "table", where)),
            url=str(_require(spec, "url", where)),
            variables=variables,
            primary_key=_names(_require(spec, "primary_key", where), f"{where}.primary_key"),
            required_variable=required,
            forecast_days=forecast_days if name in LIVE_RESOURCES else None,
        )

    return Settings(
        dataset_name=str(_require(ingestion, "dataset_name", "ingestion")),
        timezone=str(_require(ingestion, "timezone", "ingestion")),
        http=HttpSettings(
            request_timeout_seconds=_positive_number(
                _require(http, "request_timeout_seconds", "http"), "http.request_timeout_seconds"
            ),
            max_attempts=_positive_number(
                _require(http, "max_attempts", "http"), "http.max_attempts", integer=True
            ),
            backoff_seconds=float(backoff),
            max_retry_delay_seconds=_positive_number(
                _require(http, "max_retry_delay_seconds", "http"), "http.max_retry_delay_seconds"
            ),
            max_weighted_calls_per_minute=_positive_number(
                _require(http, "max_weighted_calls_per_minute", "http"),
                "http.max_weighted_calls_per_minute",
            ),
        ),
        history=HistorySettings(
            since=since,
            chunk_days=chunk_days,
            min_days=min_days,
            batch_weighted_calls=_positive_number(
                _require(history, "batch_weighted_calls", "history"), "history.batch_weighted_calls"
            ),
            era5_delay_days=_positive_number(
                _require(history, "era5_delay_days", "history"),
                "history.era5_delay_days",
                integer=True,
            ),
        ),
        endpoints=endpoints,
        cities_table=str(_require(_require(raw, "cities", str(path)), "table", "cities")),
    )


# --------------------------------------------------------------------------- cities


@dataclass(frozen=True)
class City:
    city_id: str
    name: str
    country_code: str
    continent: str
    latitude: float
    longitude: float
    elevation_m: int
    timezone: str
    population: int
    koppen_class: str
    in_dev: bool
    selection_note: str

    def as_row(self) -> dict[str, Any]:
        return {column: getattr(self, column) for column in CITY_COLUMNS}


def load_cities(path: Path) -> list[City]:
    """Read cities.csv; any malformed row fails with its line number."""
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != CITY_COLUMNS:
            raise ConfigError(f"{path}: header must be {','.join(CITY_COLUMNS)}")
        cities: list[City] = []
        for row in reader:
            where = f"{path}:{reader.line_num}"
            try:
                city = City(
                    city_id=row["city_id"],
                    name=row["name"],
                    country_code=row["country_code"],
                    continent=row["continent"],
                    latitude=float(row["latitude"]),
                    longitude=float(row["longitude"]),
                    elevation_m=int(row["elevation_m"]),
                    timezone=row["timezone"],
                    population=int(row["population"]),
                    koppen_class=row["koppen_class"],
                    in_dev={"true": True, "false": False}[row["in_dev"]],
                    selection_note=row["selection_note"],
                )
            except (ValueError, KeyError, TypeError) as err:
                raise ConfigError(f"{where}: malformed row {row}: {err!r}") from err
            if not re.fullmatch(r"[a-z0-9]+(_[a-z0-9]+)*", city.city_id):
                raise ConfigError(f"{where}: city_id '{city.city_id}' is not a lowercase slug")
            if not re.fullmatch(r"[A-Z]{2}", city.country_code):
                raise ConfigError(
                    f"{where}: country_code '{city.country_code}' is not ISO 3166-1 alpha-2"
                )
            if city.continent not in CONTINENTS:
                raise ConfigError(f"{where}: unknown continent '{city.continent}'")
            if city.koppen_class not in KOPPEN_CLASSES:
                raise ConfigError(f"{where}: unknown Koppen class '{city.koppen_class}'")
            if not (-90 <= city.latitude <= 90 and -180 <= city.longitude <= 180):
                raise ConfigError(f"{where}: coordinates out of range for {city.city_id}")
            if not (city.name and city.timezone and city.selection_note) or city.population < 0:
                raise ConfigError(f"{where}: empty field or negative population for {city.city_id}")
            cities.append(city)
    ids = [city.city_id for city in cities]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates or not cities:
        raise ConfigError(f"{path}: no cities, or duplicate city_id: {duplicates}")
    return cities


def select_cities(cities: Sequence[City], subset: Subset) -> list[City]:
    """All cities, or the `dev` subset: those flagged `in_dev` (a few contrasting ones)."""
    if subset == "all":
        return list(cities)
    if subset == "dev":
        chosen = [city for city in cities if city.in_dev]
        if not chosen:
            raise ConfigError("no city has in_dev = true")
        return chosen
    raise ValueError(f"subset must be 'all' or 'dev', got {subset!r}")


# ------------------------------------------------------------- call weight and pacing


def weighted_calls(variables: int, days: float) -> float:
    """Open-Meteo's weight of one request for one location.

    max(1, variables / 10) x max(1, days / 14). The pricing page publishes no
    formula, only examples: 2 weeks of 15 variables are 1.5 calls and 4 weeks are
    3.0 (read 2026-11-28). The product reproduces both, which holds only if the
    4-week example also has 15 variables; the page does not say. It is inferred
    from those examples, so the first real runs check it against what the quota
    actually drops by (ADR-0057).
    """
    return max(1.0, variables / 10) * max(1.0, days / 14)


class Pacer:
    """Spaces request starts so the weighted calls stay under a per-minute rate.

    A request of weight w books w x (60 / rate) seconds: the next request starts
    no earlier. The clock and the sleep are injected, so a test needs no real time.
    """

    def __init__(
        self,
        max_weighted_calls_per_minute: float,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._seconds_per_call = 60.0 / max_weighted_calls_per_minute
        self._sleep = sleep
        self._clock = clock
        self._next_start: float | None = None

    def wait(self, weight: float) -> None:
        now = self._clock()
        if self._next_start is not None and now < self._next_start:
            self._sleep(self._next_start - now)
            now = self._next_start
        self._next_start = now + weight * self._seconds_per_call


class OpenMeteoClient:
    """GET requests with pacing, a bounded retry, and a count of weighted calls.

    The retry is dlt's HTTP client: 429, any 5xx, connection errors and timeouts are
    retried `max_attempts` times in all, with exponential waits. Any other status
    fails at once. When the attempts are spent the error carries the API's own
    `reason`, which says whether the minute, the hour or the day is spent.
    """

    def __init__(
        self,
        http: HttpSettings,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = http
        self._pacer = Pacer(http.max_weighted_calls_per_minute, sleep=sleep, clock=clock)
        self._client = requests.Client(
            request_timeout=http.request_timeout_seconds,
            request_max_attempts=http.max_attempts,
            request_backoff_factor=http.backoff_seconds,
            request_max_retry_delay=http.max_retry_delay_seconds,
            raise_for_status=True,
        )
        self.requests = 0
        self.weighted_calls = 0.0

    def get(self, endpoint: Endpoint, city: City, params: dict[str, str], weight: float) -> Any:
        where = f"{endpoint.name} ({endpoint.url}) for city '{city.city_id}'"
        self._pacer.wait(weight)
        # Counted when sent: a request that fails still used the quota.
        self.requests += 1
        self.weighted_calls += weight
        try:
            response = self._client.get(endpoint.url, params=params)
            return response.json()
        except requests.HTTPError as err:
            status = err.response.status_code if err.response is not None else None
            retried = status == 429 or (status is not None and 500 <= status < 600)
            attempts = f" after {self._http.max_attempts} attempts" if retried else ""
            raise OpenMeteoError(
                f"{where}: HTTP {status}{attempts}: {_reason(err.response)}"
            ) from err
        except requests.RequestException as err:
            raise OpenMeteoError(f"{where}: {type(err).__name__}: {err}") from err


def _reason(response: Any) -> str:
    """The API's own explanation of an error, or the start of the body."""
    if response is None:
        return "no response"
    try:
        body = response.json()
    except ValueError:
        return str(response.text)[:200]
    if isinstance(body, dict) and "reason" in body:
        return str(body["reason"])
    return str(response.text)[:200]


# --------------------------------------------------------------------------- parsing


@dataclass(frozen=True)
class Hourly:
    times: list[datetime]
    values: dict[str, list[float | None]]


def parse_hourly(
    body: Any,
    variables: Sequence[str],
    *,
    where: str,
    required_variable: str,
    hours: int | None = None,
    first: datetime | None = None,
) -> Hourly:
    """Check an Open-Meteo hourly response and return its arrays.

    Rejects, naming `where`: an error body, an offset from UTC, a missing or
    unexpected variable, arrays of different lengths, hours that are not
    consecutive, a number of hours or a first hour other than expected, a value that
    is not a number or null, and a window in which `required_variable` is never set.
    """
    hourly = _hourly_arrays(body, variables, where=where)
    times = _hourly_times(hourly["time"], where=where, hours=hours, first=first)
    _check_values(hourly, variables, where=where, required_variable=required_variable)
    return Hourly(times=times, values={name: hourly[name] for name in variables})


def _hourly_arrays(body: Any, variables: Sequence[str], *, where: str) -> dict[str, Any]:
    """The `hourly` object of a UTC response: exactly the requested arrays, one length."""
    if not isinstance(body, dict):
        raise OpenMeteoError(f"{where}: the response is not a JSON object")
    if body.get("error"):
        raise OpenMeteoError(f"{where}: error response: {body.get('reason')}")
    offset = body.get("utc_offset_seconds")
    if isinstance(offset, bool) or offset != 0:
        raise OpenMeteoError(f"{where}: utc_offset_seconds is {offset!r}, expected 0 (UTC)")
    hourly = body.get("hourly")
    if not isinstance(hourly, dict):
        raise OpenMeteoError(f"{where}: no 'hourly' object in the response")
    expected = {"time", *variables}
    if set(hourly) != expected:
        raise OpenMeteoError(
            f"{where}: hourly variables differ from the request: "
            f"missing {sorted(expected - set(hourly))}, unexpected {sorted(set(hourly) - expected)}"
        )
    raw_times = hourly["time"]
    if not isinstance(raw_times, list) or not raw_times:
        raise OpenMeteoError(f"{where}: 'time' is not a non-empty list")
    for name in variables:
        values = hourly[name]
        if not isinstance(values, list) or len(values) != len(raw_times):
            length = len(values) if isinstance(values, list) else values
            raise OpenMeteoError(
                f"{where}: '{name}' has length {length}, but 'time' has {len(raw_times)}"
            )
    return hourly


def _hourly_times(
    raw_times: list[Any], *, where: str, hours: int | None, first: datetime | None
) -> list[datetime]:
    """The hours as UTC datetimes, consecutive, and as many and from where expected."""
    try:
        times = [datetime.strptime(str(t), "%Y-%m-%dT%H:%M").replace(tzinfo=UTC) for t in raw_times]
    except ValueError as err:
        raise OpenMeteoError(f"{where}: a time is not YYYY-MM-DDTHH:MM: {err}") from err
    for index, moment in enumerate(times):
        if moment != times[0] + timedelta(hours=index):
            raise OpenMeteoError(
                f"{where}: hours are not consecutive at index {index}: {raw_times[index]}"
            )
    if hours is not None and len(times) != hours:
        raise OpenMeteoError(f"{where}: {len(times)} hours returned, {hours} expected")
    if first is not None and times[0] != first:
        raise OpenMeteoError(
            f"{where}: first hour is {raw_times[0]}, expected {first:%Y-%m-%dT%H:%M}"
        )
    return times


def _check_values(
    hourly: dict[str, Any], variables: Sequence[str], *, where: str, required_variable: str
) -> None:
    """Every value is a finite number or null, and `required_variable` is set at least once."""
    raw_times = hourly["time"]
    for name in variables:
        for index, value in enumerate(hourly[name]):
            if value is None:
                continue
            if (
                isinstance(value, bool)
                or not isinstance(value, int | float)
                or not math.isfinite(value)
            ):
                raise OpenMeteoError(
                    f"{where}: '{name}' at {raw_times[index]} is {value!r}, not a number"
                )
    if all(value is None for value in hourly[required_variable]):
        raise OpenMeteoError(f"{where}: '{required_variable}' is null for the whole window")


def _rows(
    city: City, hourly: Hourly, variables: Sequence[str], extra: dict[str, Any]
) -> list[dict[str, Any]]:
    return [
        {
            "city_id": city.city_id,
            "valid_at": moment,
            **extra,
            **{name: hourly.values[name][index] for name in variables},
        }
        for index, moment in enumerate(hourly.times)
    ]


# --------------------------------------------------------------------- table hints


def _columns(endpoint: Endpoint, extra: dict[str, str]) -> dict[str, dict[str, Any]]:
    columns: dict[str, dict[str, Any]] = {
        "city_id": {"data_type": "text", "nullable": False},
        "valid_at": {"data_type": "timestamp", "nullable": False},
    }
    columns.update({name: {"data_type": kind, "nullable": False} for name, kind in extra.items()})
    # One type for every measure, so a response that sends an integer today and a
    # fraction tomorrow cannot change it.
    columns.update({name: {"data_type": "double"} for name in endpoint.variables})
    return columns


def table_hints(settings: Settings) -> dict[str, dict[str, Any]]:
    """dlt hints for each table the `open_meteo` resource writes to, by table name."""
    extra = {
        "forecast": {"issued_at": "timestamp"},
        "air_quality": {"fetched_at": "timestamp"},
        "previous_runs": {},
        "era5": {},
    }
    return {
        endpoint.table: {
            "write_disposition": "merge",
            "primary_key": list(endpoint.primary_key),
            "columns": _columns(endpoint, extra[endpoint.name]),
            # Rows are built from the declared columns, so neither a new column nor a
            # changed type may appear: either fails the run instead of evolving.
            "schema_contract": {"data_type": "freeze", "columns": "freeze"},
        }
        for endpoint in settings.endpoints.values()
    }


CITY_COLUMN_TYPES = {
    "city_id": "text",
    "name": "text",
    "country_code": "text",
    "continent": "text",
    "latitude": "double",
    "longitude": "double",
    "elevation_m": "bigint",
    "timezone": "text",
    "population": "bigint",
    "koppen_class": "text",
    "in_dev": "bool",
    "selection_note": "text",
}


# ------------------------------------------------------------------------- requests


def _request_params(
    settings: Settings, endpoint: Endpoint, city: City, extra: dict[str, str]
) -> dict[str, str]:
    return {
        "latitude": str(city.latitude),
        "longitude": str(city.longitude),
        "hourly": ",".join(endpoint.variables),
        "timezone": settings.timezone,
        **extra,
    }


def _live_rows(
    settings: Settings,
    client: OpenMeteoClient,
    cities: Sequence[City],
    resources: Sequence[str],
    now: datetime,
) -> Iterator[Any]:
    issued_at = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    today = now.astimezone(UTC).date()
    for name in resources:
        endpoint = settings.endpoints[name]
        days = cast(int, endpoint.forecast_days)
        weight = weighted_calls(len(endpoint.variables), days)
        for city in cities:
            params = _request_params(settings, endpoint, city, {"forecast_days": str(days)})
            body = client.get(endpoint, city, params, weight)
            hourly = parse_hourly(
                body,
                endpoint.variables,
                where=f"{endpoint.name} for city '{city.city_id}'",
                required_variable=endpoint.required_variable,
                hours=24 * days,
            )
            # The forecast starts at midnight UTC of today; a different day is a stale answer.
            if not today - timedelta(days=1) <= hourly.times[0].date() <= today:
                raise OpenMeteoError(
                    f"{endpoint.name} for city '{city.city_id}': starts at "
                    f"{hourly.times[0]:%Y-%m-%dT%H:%M}, not at today ({today}) in UTC"
                )
            stamp = {"issued_at": issued_at} if name == "forecast" else {"fetched_at": now}
            rows = _rows(city, hourly, endpoint.variables, stamp)
            yield dlt.mark.with_table_name(rows, endpoint.table)


@dataclass(frozen=True)
class Task:
    """One history request: a resource, a city, and days start..end (both included)."""

    resource: str
    city: City
    start: date
    end: date


def plan_history(
    resources: Sequence[str],
    cities: Sequence[City],
    *,
    since: date,
    ends: dict[str, date],
    chunk_days: int,
    min_days: int,
    through: Callable[[str, str], date],
) -> Iterator[Task]:
    """The requests still to make, in time order: chunk, then resource, then city.

    `ends` is the last day each resource can serve; `through(resource, city_id)` is
    the first day not loaded yet. Time order keeps the lake usable at any stop:
    every resource has the same days. A chunk is `chunk_days` long counted from
    `since`; a window that stopped mid-chunk resumes from `through`.

    Two rules keep the cost of a steady state at one request per window:

    - A request costs the same for one day as for fourteen, so a (resource, city)
      with fewer than `min_days` days pending when the plan first reaches it is
      left for a later run. A backfill owes years, so it is never held back; its
      last few days wait with the rest.
    - A window whose remaining days fit in one request is sent as one, instead of
      being cut at the next chunk boundary into two.
    """
    owed: dict[tuple[str, str], bool] = {}
    finished: set[tuple[str, str]] = set()
    chunk_start = since
    last = max(ends[name] for name in resources)
    while chunk_start <= last:
        chunk_end = chunk_start + timedelta(days=chunk_days - 1)
        for name in resources:
            for city in cities:
                pair = (name, city.city_id)
                if pair in finished:
                    continue
                first = through(name, city.city_id)
                if pair not in owed:
                    owed[pair] = (ends[name] - first).days + 1 >= min_days
                if not owed[pair]:
                    continue
                start = max(chunk_start, first)
                if start > ends[name]:
                    continue
                if (ends[name] - start).days + 1 <= chunk_days:
                    end = ends[name]
                    finished.add(pair)
                else:
                    end = chunk_end
                # A pair loaded past this chunk, by an earlier batch: nothing left in it.
                if start > end:
                    continue
                yield Task(name, city, start, end)
        chunk_start += timedelta(days=chunk_days)


def settled_ends(settings: Settings, now: datetime, until: date | None) -> dict[str, date]:
    """The last day each history resource can serve: yesterday, or ERA5's delay behind today."""
    today = now.astimezone(UTC).date()
    ends = {
        "previous_runs": today - timedelta(days=1),
        "air_quality": today - timedelta(days=1),
        "era5": today - timedelta(days=settings.history.era5_delay_days),
    }
    return {name: min(end, until) if until else end for name, end in ends.items()}


@dataclass
class BatchResult:
    """What one pipeline run did, filled in by the history resource while it extracts."""

    finished: bool = False
    remaining_requests: int = 0
    remaining_weighted_calls: float = 0.0
    waiting_pairs: int = 0


def _history_rows(
    settings: Settings,
    client: OpenMeteoClient,
    cities: Sequence[City],
    resources: Sequence[str],
    *,
    now: datetime,
    since: date,
    ends: dict[str, date],
    min_days: int,
    cap: float,
    result: BatchResult,
) -> Iterator[Any]:
    # dlt keeps this dict in its pipeline state, which it saves with the load and restores
    # from the destination. `through[city]` is the first day not loaded yet.
    state = dlt.current.resource_state().setdefault("history", {})
    for name in resources:
        entry = state.setdefault(name, {"since": since.isoformat(), "through": {}})
        if entry["since"] != since.isoformat():
            raise HistoryStateError(
                f"{name}: its history was started from {entry['since']}, not {since}. A history "
                "cannot be extended backwards or moved to another day without a gap or a "
                "duplicate; use the same --since, or restart the history from the new day with "
                f"a run of the open_meteo_history job tagged {RESTART_TAG}=true, which drops "
                "every Open-Meteo table and its progress first (docs/runbook.md)"
            )

    def through(name: str, city_id: str) -> date:
        entry = state[name]
        return date.fromisoformat(entry["through"].get(city_id, entry["since"]))

    def weight(task: Task) -> float:
        endpoint = settings.endpoints[task.resource]
        return weighted_calls(len(endpoint.variables), (task.end - task.start).days + 1)

    # Pairs with some days pending, but fewer than `min_days`: they wait for a later run.
    result.waiting_pairs = sum(
        1
        for name in resources
        for city in cities
        if 0 < (ends[name] - through(name, city.city_id)).days + 1 < min_days
    )
    plan = plan_history(
        resources,
        cities,
        since=since,
        ends=ends,
        chunk_days=settings.history.chunk_days,
        min_days=min_days,
        through=through,
    )
    for task in plan:
        if client.weighted_calls + weight(task) > cap + _EPSILON:
            # Stop cleanly at the first request that does not fit; count what is left.
            result.remaining_requests = 1
            result.remaining_weighted_calls = weight(task)
            for later in plan:
                result.remaining_requests += 1
                result.remaining_weighted_calls += weight(later)
            return
        endpoint = settings.endpoints[task.resource]
        days = (task.end - task.start).days + 1
        extra = {"start_date": task.start.isoformat(), "end_date": task.end.isoformat()}
        body = client.get(
            endpoint,
            task.city,
            _request_params(settings, endpoint, task.city, extra),
            weight(task),
        )
        hourly = parse_hourly(
            body,
            endpoint.variables,
            where=(
                f"{endpoint.name} for city '{task.city.city_id}' "
                f"{task.start.isoformat()}..{task.end.isoformat()}"
            ),
            required_variable=endpoint.required_variable,
            hours=24 * days,
            first=datetime(task.start.year, task.start.month, task.start.day, tzinfo=UTC),
        )
        stamp = {"fetched_at": now} if task.resource == "air_quality" else {}
        rows = _rows(task.city, hourly, endpoint.variables, stamp)
        state[task.resource]["through"][task.city.city_id] = (
            task.end + timedelta(days=1)
        ).isoformat()
        yield dlt.mark.with_table_name(rows, endpoint.table)
    result.finished = True


# ------------------------------------------------------------------------ the source


def _source(
    settings: Settings,
    cities: Sequence[City],
    rows: Callable[[], Iterator[Any]],
) -> DltSource:
    """The cities table (replaced) and the `open_meteo` resource, which writes to many tables."""

    @dlt.source(name=SOURCE_NAME)
    def open_meteo() -> Iterator[Any]:
        cities_table = dlt.resource(
            [city.as_row() for city in cities],
            name=CITIES_RESOURCE_NAME,
            table_name=settings.cities_table,
            write_disposition="replace",
            primary_key="city_id",
            columns={
                name: {"data_type": kind, "nullable": False}
                for name, kind in CITY_COLUMN_TYPES.items()
            },
            schema_contract={"data_type": "freeze", "columns": "freeze"},
        )
        # One generator, several tables: each table's hints are declared once, and every
        # batch of rows names the table it belongs to.
        measurements = dlt.resource(rows, name=RESOURCE_NAME)
        for table, hints in table_hints(settings).items():
            measurements.apply_hints(table_name=table, create_table_variant=True, **hints)
        yield cities_table
        yield measurements

    return open_meteo()


def _deferred(
    make: Callable[..., Iterator[Any]], *args: Any, **kwargs: Any
) -> Callable[[], Iterator[Any]]:
    """`make` with its arguments bound now, as a function dlt can call with none.

    (`functools.partial` would do, but dlt reads a keyword default of a resource
    function as configuration it must resolve.)
    """

    def rows() -> Iterator[Any]:
        return make(*args, **kwargs)

    return rows


@dataclass
class RunReport:
    """What an invocation did. `rows` counts rows handed to dlt, not rows now in a table."""

    rows: dict[str, int] = field(default_factory=dict)
    requests: int = 0
    weighted_calls: float = 0.0
    remaining_requests: int = 0
    remaining_weighted_calls: float = 0.0
    # History only: (resource, city) pairs that had some days pending, but fewer than
    # `min_days`, when the run started. They wait for a later run.
    waiting_pairs: int = 0


def _new_pipeline(destination: str | Destination[Any, Any], settings: Settings) -> dlt.Pipeline:
    return dlt.pipeline(
        pipeline_name=SOURCE_NAME,
        destination=destination,
        dataset_name=settings.dataset_name,
    )


def _rebuild_cities_if_changed(
    pipeline: dlt.Pipeline, settings: Settings, cities: Sequence[City]
) -> None:
    """Rebuild the city table, alone, when its columns in the code differ from the lake's.

    The table's contract is frozen, so a run refuses a column the lake's table lacks, and
    so the first run after a reviewed change to `CITY_COLUMN_TYPES` would fail. The table
    holds nothing but `cities.csv` and is replaced on every run, so dropping it loses
    nothing: dlt's `drop_resources` refresh drops it and what dlt's schema records of it,
    and loads it again from the code's columns. The other tables, and the history
    progress kept in the `open_meteo` resource's state, are not selected and stay. The
    contract stays frozen for the rows: a row with a column the code does not declare is
    still refused. A rebuild that fails midway leaves no city table, which the next run
    creates as on a first load.
    """
    pipeline.sync_destination()
    if not pipeline.default_schema_name:
        return
    stored = pipeline.default_schema.tables.get(settings.cities_table)
    if stored is None:
        return
    lake = {
        name: column.get("data_type")
        for name, column in stored["columns"].items()
        if not name.startswith("_dlt_")
    }
    if lake == CITY_COLUMN_TYPES:
        return
    added = sorted(set(CITY_COLUMN_TYPES) - set(lake))
    removed = sorted(set(lake) - set(CITY_COLUMN_TYPES))
    retyped = sorted(
        n for n in set(lake) & set(CITY_COLUMN_TYPES) if lake[n] != CITY_COLUMN_TYPES[n]
    )
    logger.info(
        "the city table's columns changed (added %s, removed %s, retyped %s): rebuilding it",
        added,
        removed,
        retyped,
    )
    source = _source(settings, cities, lambda: iter(())).with_resources(CITIES_RESOURCE_NAME)
    pipeline.run(source, refresh="drop_resources")


def _run(
    pipeline: dlt.Pipeline,
    source: DltSource,
    refresh: Literal["drop_resources"] | None = None,
) -> None:
    """Run the pipeline; surface this module's own error, which dlt wraps, as itself."""
    try:
        # dlt types `refresh` without None, though None is its default: pass it only when set.
        if refresh is None:
            pipeline.run(source)
        else:
            pipeline.run(source, refresh=refresh)
    except PipelineStepFailed as err:
        cause = err.__cause__
        while cause is not None and not isinstance(cause, OpenMeteoError | HistoryStateError):
            cause = cause.__cause__
        if cause is None:
            raise
        raise cause from cause.__cause__


def _count_rows(pipeline: dlt.Pipeline, report: RunReport, settings: Settings) -> None:
    trace = pipeline.last_trace
    normalized = trace.last_normalize_info if trace else None
    if normalized is None:
        return
    tables = {settings.cities_table, *(e.table for e in settings.endpoints.values())}
    for table, count in normalized.row_counts.items():
        if table in tables:
            report.rows[table] = report.rows.get(table, 0) + count


def _check_now(now: datetime) -> None:
    if now.tzinfo is None:
        raise ValueError(f"now must be timezone-aware (UTC); got naive {now.isoformat()}")


def _check_resources(resources: Sequence[str], allowed: Sequence[str]) -> None:
    unknown = [name for name in resources if name not in allowed]
    if unknown or not resources or len(set(resources)) != len(resources):
        raise ValueError(
            f"resources must be distinct names among {list(allowed)}, got {list(resources)}"
        )


def _log_report(kind: str, report: RunReport) -> None:
    logger.info(
        "open_meteo %s run: %d requests, %.1f weighted calls (free tier: 10,000 a day)",
        kind,
        report.requests,
        report.weighted_calls,
    )


def run_live(
    destination: str | Destination[Any, Any],
    *,
    now: datetime,
    subset: Subset,
    resources: Sequence[str] = LIVE_RESOURCES,
    config_path: Path = CONFIG_PATH,
    cities_path: Path = CITIES_PATH,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> RunReport:
    """Load the newest forecasts of the chosen cities, and the city table.

    `forecast` rows carry `issued_at`, `now` floored to the hour, so a rerun within
    the hour merges onto the same rows; `air_quality` rows carry `fetched_at` and the
    latest value wins.
    """
    _check_now(now)
    _check_resources(resources, LIVE_RESOURCES)
    settings = load_config(config_path)
    cities = select_cities(load_cities(cities_path), subset)
    client = OpenMeteoClient(settings.http, sleep=sleep, clock=clock)
    source = _source(settings, cities, lambda: _live_rows(settings, client, cities, resources, now))
    pipeline = _new_pipeline(destination, settings)
    _rebuild_cities_if_changed(pipeline, settings, cities)
    _run(pipeline, source)
    report = RunReport(requests=client.requests, weighted_calls=client.weighted_calls)
    _count_rows(pipeline, report, settings)
    _log_report("live", report)
    return report


def run_history(
    destination: str | Destination[Any, Any],
    *,
    now: datetime,
    subset: Subset,
    max_weighted_calls: float,
    resources: Sequence[str] = HISTORY_RESOURCES,
    since: date | None = None,
    until: date | None = None,
    min_days: int | None = None,
    restart: bool = False,
    config_path: Path = CONFIG_PATH,
    cities_path: Path = CITIES_PATH,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> RunReport:
    """Load past days, as far as `max_weighted_calls` allows; the next call resumes.

    For each (resource, city) dlt's state holds the first day not loaded yet. A run
    asks only for what lies after it, up to yesterday (ERA5: its delay behind today),
    in requests of at most `chunk_days` days. It stops before the first request that
    would pass the budget and reports what remains. Weekly runs and the first backfill
    are the same call, with a different budget.

    A (resource, city) with fewer than `min_days` days pending (default
    `history.min_days`) is left for a later run: a request costs the same for one day
    as for fourteen, so a daily run would otherwise pay a week's price for a day.

    The work is committed in batches of `batch_weighted_calls`, so a failure (a spent
    quota, say) keeps everything loaded before the failing batch.

    `restart` starts the history again from `since`. The first batch runs with dlt's
    `drop_resources` refresh: before it extracts, dlt wipes the state of the source's two
    resources (`open_meteo`, whose history progress is refused when its `since` differs, and
    `cities`), and its load drops every table they write (the forecast, air quality, Previous
    Runs, ERA5 and the cities) with what dlt's schema records of them, then creates them again
    from the code's columns. The batches after it, and the next runs, resume from the new
    state as any run does. A restart that fails before its first batch is loaded leaves the
    lake as it was; one that fails later keeps that batch, and the next run resumes from it.
    """
    _check_now(now)
    _check_resources(resources, HISTORY_RESOURCES)
    if max_weighted_calls <= 0:
        raise ValueError(f"max_weighted_calls must be positive, got {max_weighted_calls}")
    if min_days is not None and min_days < 1:
        raise ValueError(f"min_days must be at least 1, got {min_days}")
    settings = load_config(config_path)
    cities = select_cities(load_cities(cities_path), subset)
    start = since or settings.history.since
    wait_days = settings.history.min_days if min_days is None else min_days
    ends = settled_ends(settings, now, until)
    client = OpenMeteoClient(settings.http, sleep=sleep, clock=clock)
    pipeline = _new_pipeline(destination, settings)
    _rebuild_cities_if_changed(pipeline, settings, cities)
    report = RunReport()
    first_batch = True
    while True:
        spent = client.weighted_calls
        left = max_weighted_calls - spent
        cap = spent + min(settings.history.batch_weighted_calls, left)
        result = BatchResult()
        rows = _deferred(
            _history_rows,
            settings,
            client,
            cities,
            resources,
            now=now,
            since=start,
            ends=ends,
            min_days=wait_days,
            cap=cap,
            result=result,
        )
        source = _source(settings, cities, rows)
        _run(pipeline, source, refresh="drop_resources" if restart and first_batch else None)
        _count_rows(pipeline, report, settings)
        report.remaining_requests = result.remaining_requests
        report.remaining_weighted_calls = result.remaining_weighted_calls
        if first_batch:
            report.waiting_pairs = result.waiting_pairs
            first_batch = False
        # Done; or the whole budget, not just this batch's share, was what stopped it; or a
        # batch that made no request could not fit even one.
        if result.finished or left <= settings.history.batch_weighted_calls:
            break
        if client.weighted_calls == spent:
            break
    report.requests = client.requests
    report.weighted_calls = client.weighted_calls
    if restart:
        logger.info(
            "open_meteo history run: restarted from %s; every Open-Meteo table was dropped first",
            start.isoformat(),
        )
    _log_report("history", report)
    if report.waiting_pairs:
        logger.info(
            "open_meteo history run: %d (resource, city) pairs wait for %d days to be pending",
            report.waiting_pairs,
            wait_days,
        )
    return report


# ------------------------------------------------------------------------------ CLI


def _date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as err:
        raise argparse.ArgumentTypeError(f"'{text}' is not a date such as 2024-02-01") from err


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value < 1:
        raise argparse.ArgumentTypeError(f"'{text}' is not a whole number of at least 1")
    return value


def _print_report(report: RunReport) -> None:
    for table, count in sorted(report.rows.items()):
        print(f"handed to dlt: {count} rows for {table}")
    print(f"weighted calls this run: {report.weighted_calls:.1f} ({report.requests} requests)")
    if report.remaining_requests:
        print(
            f"remaining: {report.remaining_requests} requests, "
            f"{report.remaining_weighted_calls:.1f} weighted calls; run again to continue"
        )
    if report.waiting_pairs:
        print(f"waiting: {report.waiting_pairs} (resource, city) pairs with too few days pending")


def main(argv: Sequence[str], now: datetime) -> int:
    parser = argparse.ArgumentParser(description="Load Open-Meteo weather and air quality.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("live", "the newest forecasts: weather and air quality, as at `now`"),
        ("history", "past days, as far as the budget allows; the next run resumes"),
    ):
        command = commands.add_parser(name, help=text, description=text)
        # No default: Dagster loads into ducklake, a developer into a local ducklake or
        # duckdb, and a default would pick one silently.
        command.add_argument(
            "--destination",
            required=True,
            help="dlt destination: ducklake (prod, or a local lake) or duckdb",
        )
        # No default either: a local run must not load the whole list by omission.
        command.add_argument(
            "--cities",
            required=True,
            choices=("all", "dev"),
            help="all cities, or the dev subset (those flagged in_dev)",
        )
    live = commands.choices["live"]
    live.add_argument("--resources", nargs="+", choices=LIVE_RESOURCES, default=LIVE_RESOURCES)
    history = commands.choices["history"]
    history.add_argument(
        "--resources", nargs="+", choices=HISTORY_RESOURCES, default=HISTORY_RESOURCES
    )
    history.add_argument(
        "--max-weighted-calls",
        required=True,
        type=float,
        help="stop before the request that would pass this many weighted calls in this invocation",
    )
    history.add_argument(
        "--min-days",
        type=_positive_int,
        help="leave a (resource, city) with fewer days pending for a later run "
        "(default: history.min_days in source.yaml; 1 loads whatever is pending)",
    )
    history.add_argument(
        "--since",
        type=_date,
        help="first day of the history (default: history.since in source.yaml)",
    )
    history.add_argument(
        "--until", type=_date, help="last day to load, if earlier than what the API has settled"
    )
    args = parser.parse_args(argv)
    if args.command == "live":
        report = run_live(args.destination, now=now, subset=args.cities, resources=args.resources)
    else:
        report = run_history(
            args.destination,
            now=now,
            subset=args.cities,
            max_weighted_calls=args.max_weighted_calls,
            resources=args.resources,
            since=args.since,
            until=args.until,
            min_days=args.min_days,
        )
    _print_report(report)
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main(sys.argv[1:], datetime.now(UTC)))
