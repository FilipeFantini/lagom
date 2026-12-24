"""Load the bronze fixtures in ci/ into the DuckLake the CI build uses.

bronze_usgs_events.sql, then bronze_open_meteo.sql and the year of history it needs for the
endurance study. Reads the same LAGOM_LAKE_* variables as the dbt `lake` target, so the
fixture lands in the catalog dbt will attach. The catalog is a local file here; nothing reaches R2.
Safe to run twice: the tables are replaced, not appended to.
"""

import os
import sys
from pathlib import Path

import duckdb


# Every table the fixtures create: each must hold rows, or the build would test nothing.
FIXTURES = {
    "bronze_usgs_events.sql": ("usgs_events",),
    "bronze_open_meteo.sql": (
        "open_meteo_cities",
        "open_meteo_forecast",
        "open_meteo_air_quality",
        "open_meteo_previous_runs",
        "open_meteo_era5",
    ),
    # Adds rows to two tables the file above creates, so it comes after it.
    "bronze_open_meteo_year.sql": ("open_meteo_air_quality", "open_meteo_previous_runs"),
}


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def main() -> None:
    catalog = os.environ["LAGOM_LAKE_CATALOG"]
    data_path = os.environ["LAGOM_LAKE_DATA_PATH"]
    schema = os.environ["LAGOM_LAKE_METADATA_SCHEMA"]

    connection = duckdb.connect()
    connection.execute("INSTALL ducklake; LOAD ducklake")
    # ATTACH takes no parameters, so the values are quoted as SQL literals.
    connection.execute(
        f"ATTACH {_literal(catalog)} AS lake "
        f"(DATA_PATH {_literal(data_path)}, METADATA_SCHEMA {_literal(schema)})"
    )
    connection.execute("USE lake")
    for name, tables in FIXTURES.items():
        connection.execute((Path(__file__).parent / name).read_text())
        for table in tables:
            row = connection.execute(f"select count(*) from bronze.{table}").fetchone()
            if row is None or row[0] == 0:
                sys.exit(f"fixture load left bronze.{table} empty")
            print(f"fixture loaded: {row[0]} rows in bronze.{table}", file=sys.stderr)


if __name__ == "__main__":
    main()
