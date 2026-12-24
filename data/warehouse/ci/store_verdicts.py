"""Store the verdicts of the fixture's newest forecast issue in the CI lake.

The endurance verdicts are written by Python (`lagom_orchestration/verdicts.py`), not by dbt,
and the gold models over them read the lake's tables; an `open_meteo_live` run builds the
forecast's gold, stores the verdicts, and then builds those models. CI does the same, in
this order (`.github/workflows/ci.yml`): `dbt build` for the forecast and the cities,
this script, then `dbt build` for everything. The script is the real step, over the
fixture's gold, with the committed rule seed, and a fixed clock: the same code that judges
a real issue, so the gold models and the Endurance page are tested on what the engine writes
and not on rows made by hand.

Reads the same LAGOM_LAKE_* and LAGOM_R2_* variables as the dbt `lake` target, and imports
the code location's modules (PYTHONPATH `data/orchestration`).
"""

import sys
from datetime import UTC, datetime

from lagom_orchestration.endurance.rules import load_rules
from lagom_orchestration.lake import VERDICT_HOURLY_TABLE, VERDICT_SCHEMA, attach_lake
from lagom_orchestration.verdicts import VERDICT_KEPT_TABLE, compute_and_store

# `computed_at` of every row: a time after the fixture's newest issue (2026-11-28 12:00 UTC).
NOW = datetime(2026, 11, 28, 12, 30, tzinfo=UTC)


def main() -> None:
    connection = attach_lake()
    try:
        written = compute_and_store(connection, load_rules(), NOW)
        for table in (VERDICT_HOURLY_TABLE, VERDICT_KEPT_TABLE):
            row = connection.execute(
                f"SELECT count(*) FROM lake.{VERDICT_SCHEMA}.{table}"
            ).fetchone()
            if row is None or row[0] == 0:
                sys.exit(f"the verdict step left {VERDICT_SCHEMA}.{table} empty")
            print(f"verdicts stored: {row[0]} rows in {VERDICT_SCHEMA}.{table}", file=sys.stderr)
    finally:
        connection.close()
    print(
        f"judged {written.hours} hours of {written.cities} cities: "
        f"{sum(written.by_model_level.values())} verdicts",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
