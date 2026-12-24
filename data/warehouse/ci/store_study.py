"""Store the endurance study of the fixture's year in the CI lake (ADR-0065).

As store_verdicts.py does for the verdicts: the real step, `endurance/study.py`, over the
fixture's gold, between the two dbt builds, so that the models and the pages are tested on what
the engine writes. Reads the same LAGOM_LAKE_* and LAGOM_R2_* variables as the dbt `lake`
target, and imports the code location's modules (PYTHONPATH `data/orchestration`).
"""

import sys
from datetime import UTC, datetime

from lagom_orchestration.endurance.rules import load_rules
from lagom_orchestration.endurance.study import compute_and_store
from lagom_orchestration.lake import attach_lake

NOW = datetime(2026, 11, 28, 12, 30, tzinfo=UTC)


def main() -> None:
    connection = attach_lake()
    try:
        written = compute_and_store(connection, load_rules(), NOW)
    finally:
        connection.close()
    print(f"study stored: {written}", file=sys.stderr)


if __name__ == "__main__":
    main()
