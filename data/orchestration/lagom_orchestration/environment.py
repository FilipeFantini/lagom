"""Which environment a run is in, and what the Open-Meteo source does there (ADR-0057).

No variable of the Pod says which environment it is in: the bucket, the catalog and
the credentials differ, but none is a name. Prod's Helm values set `LAGOM_ENVIRONMENT`
on the code server, and every run Pod inherits it; a local run on the developer's
machine sets `dev` (ADR-0060). What differs by environment for the Open-Meteo source is
decided here, once: how many cities it loads (a local run keeps the quota for prod) and
how long it keeps the forecasts it fetched.

A missing or unknown value fails, naming the variable, where it is read: in the
Open-Meteo asset and in the maintenance step, not when the code location loads, so
the earthquakes keep running while the variable is being rolled out.
"""

import os
from dataclasses import dataclass
from typing import Literal

ENVIRONMENT_VAR = "LAGOM_ENVIRONMENT"


@dataclass(frozen=True)
class OpenMeteoPolicy:
    # `--cities` of the pipeline: the five contrasting cities, or the whole list.
    cities: Literal["dev", "all"]
    # Forecasts as fetched are kept this many days, then maintenance deletes them
    # (ADR-0057, decision 4).
    forecast_retention_days: int


POLICIES = {
    "dev": OpenMeteoPolicy(cities="dev", forecast_retention_days=7),
    "prod": OpenMeteoPolicy(cities="all", forecast_retention_days=30),
}


def environment_name(environment: dict[str, str] | None = None) -> str:
    """The name in `LAGOM_ENVIRONMENT` (or in `environment`), one of POLICIES' keys."""
    variables = os.environ if environment is None else environment
    name = variables.get(ENVIRONMENT_VAR)
    if not name:
        raise RuntimeError(
            f"environment variable {ENVIRONMENT_VAR} is not set: expected one of "
            f"{sorted(POLICIES)} (infra/dagster-prod/values.yaml sets it on the code server)"
        )
    if name not in POLICIES:
        raise RuntimeError(
            f"environment variable {ENVIRONMENT_VAR} is {name!r}: "
            f"expected one of {sorted(POLICIES)}"
        )
    return name


def open_meteo_policy(environment: dict[str, str] | None = None) -> OpenMeteoPolicy:
    """The policy of the environment named by `LAGOM_ENVIRONMENT` (or of `environment`)."""
    return POLICIES[environment_name(environment)]
