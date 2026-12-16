"""What the environment decides for the Open-Meteo source, and how a bad value fails."""

import os
import subprocess
import sys

import pytest

from lagom_orchestration.environment import ENVIRONMENT_VAR, OpenMeteoPolicy, open_meteo_policy


def test_dev_loads_the_dev_cities_and_keeps_forecasts_a_week() -> None:
    assert open_meteo_policy({ENVIRONMENT_VAR: "dev"}) == OpenMeteoPolicy("dev", 7)


def test_prod_loads_every_city_and_keeps_forecasts_thirty_days() -> None:
    assert open_meteo_policy({ENVIRONMENT_VAR: "prod"}) == OpenMeteoPolicy("all", 30)


def test_the_process_environment_is_read_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENVIRONMENT_VAR, "dev")
    assert open_meteo_policy().cities == "dev"


@pytest.mark.parametrize("value", [None, ""])
def test_a_missing_value_fails_naming_the_variable(value: str | None) -> None:
    environment = {} if value is None else {ENVIRONMENT_VAR: value}
    with pytest.raises(RuntimeError, match=f"{ENVIRONMENT_VAR} is not set"):
        open_meteo_policy(environment)


@pytest.mark.parametrize("value", ["production", "Prod", "staging", " dev"])
def test_an_unknown_value_fails_naming_the_variable_and_the_value(value: str) -> None:
    with pytest.raises(RuntimeError, match=f"{ENVIRONMENT_VAR} is {value!r}"):
        open_meteo_policy({ENVIRONMENT_VAR: value})


def test_the_code_location_does_not_load_without_the_variable(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """The alarm names each job's check by environment, so the name is read when the module loads.

    It was optional while it was rolled out; prod's values set it, and a code location that
    cannot name its checks must not load and run silently.
    """
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "PYTHONPATH": os.pathsep.join(sys.path),
        "HEALTHCHECKS_PING_URL": "https://hc-ping.invalid/test",
    }
    assert ENVIRONMENT_VAR not in env
    done = subprocess.run(
        [sys.executable, "-c", "import lagom_orchestration.definitions"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert done.returncode != 0
    assert f"environment variable {ENVIRONMENT_VAR} is not set" in done.stderr
