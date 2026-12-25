"""DuckLake maintenance: retention, compaction and file cleanup (ADR-0023, ADR-0026).

Each `usgs` run writes a few small Parquet files. Merging adjacent files
keeps reads fast and the R2 operation count low; expiring old snapshots and
deleting the files only they referenced keeps the bucket from growing with
history nobody reads.

The Open-Meteo forecasts are kept as fetched, one issue every two hours, and only
for a retention that depends on the environment (ADR-0057, decision 4): the rows
older than it are deleted first, so that the expiry and the cleanup that follow
can release their files.

The endurance verdicts of each forecast issue (ADR-0058, decision 9) follow the forecasts: the
rows of `gold.endurance_verdict_by_issue` issued before the same cut-off are deleted in the same
step. `gold.endurance_verdict_kept`, the permanent verdicts, is never touched.

The same module gives the read-only catalog role its privileges (ADR-0044), as
the catalog's owner, because the owner is the one who creates the tables.
"""

import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

import duckdb
import psycopg

from lagom_orchestration.redact import redact_secrets

# Snapshots younger than this stay, so a recent version of any table can
# still be read (time travel) and a reader in flight never loses its files.
SNAPSHOT_RETENTION = "7 days"

# The Open-Meteo forecasts as issued (data/sources/open_meteo/ingestion/source.yaml,
# resources.forecast.table), and the column that dates each issue.
FORECAST_SCHEMA = "bronze"
FORECAST_TABLE = "open_meteo_forecast"
FORECAST_ISSUED_COLUMN = "issued_at"

# The verdict of each hour of each forecast issue (lagom_orchestration/verdicts.py), and the
# column that dates the issue it came from. They are the rule engine's output, so they live in
# gold, beside the dbt models that read them (ADR-0064). Their sibling `endurance_verdict_kept`
# has no retention.
VERDICT_SCHEMA = "gold"
VERDICT_HOURLY_TABLE = "endurance_verdict_by_issue"
VERDICT_ISSUED_COLUMN = "issued_at"

# The catalog's read-only login (ADR-0044). CloudNativePG creates it from
# `spec.managed.roles` in postgres-prod/cluster.yaml; the grants below are
# the owner's to give, so they live here.
READER_ROLE = "lake_reader"

# DuckDB's settings in a run Pod, the same as the dbt `lake` target's
# (data/warehouse/profiles.yml). Without them DuckDB takes 80 % of the memory
# the Dagster process shares, and a compaction that grew with the Open-Meteo
# history was OOM-killed (2026-12-04 and 12-05). It spills to /tmp, the Pod's
# writable emptyDir, instead of `.tmp` in the read-only working directory.
DUCKDB_TEMP_DIRECTORY = "/tmp/duckdb"
DEFAULT_DUCKDB_MEMORY_LIMIT = "256MB"

# DuckDB uploads each Parquet file to R2 in parts, and holds a part in memory, inside the
# limit above, until it is sent. A part is this size divided by 10,000 (the S3 limit on
# parts per file), so the default 800GB gives 76.5 MiB parts: the compaction failed on
# exactly that allocation in staging (2026-12-08, #206). 50GB is the smallest value DuckDB
# accepts, and gives the 5 MiB parts that S3 and R2 require at least. A file can still
# reach 50 GB, far beyond any file of this lake.
S3_UPLOADER_MAX_FILESIZE = "50GB"

# The merge leaves files of this size or more alone. Up to DuckLake's own target, 512 MB, it
# read and rewrote each large table whole every night with the day's new files, so its
# memory grew with the history (957 MiB of 1 GiB on 2026-12-08, #216).
MERGE_MAX_FILE_SIZE_BYTES = 64_000_000


def maintenance_statements(alias: str = "lake") -> list[str]:
    """The SQL run against an attached DuckLake, in order."""
    name = _literal(alias)
    retention = _literal(SNAPSHOT_RETENTION)
    return [
        f"CALL ducklake_merge_adjacent_files({name}, max_file_size => {MERGE_MAX_FILE_SIZE_BYTES})",
        f"CALL ducklake_expire_snapshots({name}, older_than => now() - INTERVAL {retention})",
        f"CALL ducklake_cleanup_old_files({name}, cleanup_all => true)",
    ]


def _execute(connection: duckdb.DuckDBPyConnection, statement: str) -> duckdb.DuckDBPyConnection:
    """Run `statement`. An error that contains a credential is rewritten without it.

    DuckDB repeats the catalog string in an attach failure, and an error is kept in
    Dagster's event log and sent in the alarm. The strings the jobs pass hold no
    password (definitions.py); this is the second defence, for one that does. The
    rewritten error is not chained to the original.
    """
    try:
        return connection.execute(statement)
    except Exception as error:
        message = redact_secrets(str(error))
        if message == str(error):
            raise
        raise RuntimeError(message) from None


def retention_statements(
    schema: str,
    table: str,
    issued_column: str,
    retention_days: int,
    now: datetime,
    alias: str = "lake",
) -> tuple[str, str]:
    """The SQL that counts, and the SQL that deletes, the rows of an issue past the retention.

    Both read one cut-off, `retention_days` before `now`, written into the statements
    as a literal, so the count of the first is exactly the number of rows the second
    removes. The column is the issue's time, not the hour forecast: an issue is kept or
    deleted whole.
    """
    if (
        isinstance(retention_days, bool)
        or not isinstance(retention_days, int)
        or retention_days < 1
    ):
        raise ValueError(f"retention_days must be a positive integer, got {retention_days!r}")
    if now.tzinfo is None:
        raise ValueError(f"now must be timezone-aware (UTC); got naive {now.isoformat()}")
    cutoff = (now - timedelta(days=retention_days)).astimezone(UTC).isoformat()
    name = f"{_identifier(alias)}.{_identifier(schema)}.{_identifier(table)}"
    where = f"{_identifier(issued_column)} < {_literal(cutoff)}::TIMESTAMPTZ"
    return f"SELECT count(*) FROM {name} WHERE {where}", f"DELETE FROM {name} WHERE {where}"


def forecast_retention_statements(
    retention_days: int, now: datetime, alias: str = "lake"
) -> tuple[str, str]:
    """`retention_statements` for the forecast issues."""
    return retention_statements(
        FORECAST_SCHEMA, FORECAST_TABLE, FORECAST_ISSUED_COLUMN, retention_days, now, alias
    )


def verdict_retention_statements(
    retention_days: int, now: datetime, alias: str = "lake"
) -> tuple[str, str]:
    """`retention_statements` for the verdicts of each issue, at the forecasts' cut-off."""
    return retention_statements(
        VERDICT_SCHEMA, VERDICT_HOURLY_TABLE, VERDICT_ISSUED_COLUMN, retention_days, now, alias
    )


def table_exists(
    connection: duckdb.DuckDBPyConnection, schema: str, table: str, alias: str = "lake"
) -> bool:
    """Whether `schema.table` exists in the lake: asked of the catalog, not guessed."""
    row = connection.execute(
        "SELECT count(*) FROM information_schema.tables "
        "WHERE table_catalog = ? AND table_schema = ? AND table_name = ?",
        [alias, schema, table],
    ).fetchone()
    return row is not None and row[0] > 0


def forecast_table_exists(connection: duckdb.DuckDBPyConnection, alias: str = "lake") -> bool:
    """Whether a live run has loaded the forecast table yet."""
    return table_exists(connection, FORECAST_SCHEMA, FORECAST_TABLE, alias)


def verdict_table_exists(connection: duckdb.DuckDBPyConnection, alias: str = "lake") -> bool:
    """Whether a live run has stored the verdicts yet."""
    return table_exists(connection, VERDICT_SCHEMA, VERDICT_HOURLY_TABLE, alias)


def table_has_rows(
    connection: duckdb.DuckDBPyConnection, schema: str, table: str, alias: str = "lake"
) -> bool:
    """Whether `schema.table` exists in the lake and holds at least one row.

    A table not made yet and an empty one are both "no": the question is whether a first
    load is still to come. Any other failure raises.
    """
    if not table_exists(connection, schema, table, alias):
        return False
    name = f"{_identifier(alias)}.{_identifier(schema)}.{_identifier(table)}"
    row = _execute(connection, f"SELECT EXISTS (SELECT 1 FROM {name})").fetchone()
    return bool(row and row[0])


def _delete_counted(connection: duckdb.DuckDBPyConnection, statements: tuple[str, str]) -> int:
    count_sql, delete_sql = statements
    row = _execute(connection, count_sql).fetchone()
    if row is None:
        raise RuntimeError(f"no count returned by: {count_sql}")
    _execute(connection, delete_sql)
    return int(row[0])


def delete_expired_forecasts(
    connection: duckdb.DuckDBPyConnection, retention_days: int, now: datetime, alias: str = "lake"
) -> int:
    """Delete the forecast issues older than `retention_days` before `now`; return the rows.

    The table must exist (`forecast_table_exists`): a missing one raises, as any
    other failure does. Running it again deletes nothing more, because the cut-off
    only moves forward. The deleted rows' files are released later, when
    `ducklake_expire_snapshots` drops the snapshots that still see them.
    """
    return _delete_counted(connection, forecast_retention_statements(retention_days, now, alias))


def delete_expired_verdicts(
    connection: duckdb.DuckDBPyConnection, retention_days: int, now: datetime, alias: str = "lake"
) -> int:
    """Delete the verdicts of the issues older than `retention_days` before `now`; return the rows.

    The same cut-off as the forecasts', on the issue's time. Only `endurance_verdict_by_issue`:
    the permanent `endurance_verdict_kept` is another table and is not named here. The table must
    exist (`verdict_table_exists`), and a second run deletes nothing more.
    """
    return _delete_counted(connection, verdict_retention_statements(retention_days, now, alias))


def run_maintenance(
    connection: duckdb.DuckDBPyConnection,
    alias: str = "lake",
    log: Callable[[str], None] | None = None,
) -> None:
    """Run the maintenance statements in order, each named to `log` before it starts.

    A failure then shows in the run's log which statement it was: the error alone does not
    say whether the compaction, the expiry or the cleanup ran out.
    """
    for statement in maintenance_statements(alias):
        if log is not None:
            log(f"running: {statement}")
        _execute(connection, statement)


def table_sizes(connection: duckdb.DuckDBPyConnection, alias: str = "lake") -> str:
    """The live data files of each table that has any, the largest first, as one log line."""
    rows = _execute(
        connection,
        "SELECT table_name, file_count, file_size_bytes "
        f"FROM ducklake_table_info({_literal(alias)}) WHERE file_count > 0 "
        "ORDER BY file_size_bytes DESC, table_name",
    ).fetchall()
    total = sum(size for _, _, size in rows) / 1e6
    tables = ", ".join(f"{name} {size / 1e6:.1f} MB in {files}" for name, files, size in rows)
    return f"lake size: {total:.1f} MB; by table, with its files: {tables}"


class Deleted(NamedTuple):
    """The rows the retention deleted from each table; None where no run has made it yet."""

    forecasts: int | None
    verdicts: int | None


def retain_and_compact(
    connection: duckdb.DuckDBPyConnection,
    retention_days: int,
    now: datetime,
    alias: str = "lake",
    log: Callable[[str], None] | None = None,
) -> Deleted:
    """The nightly maintenance: the retention first, then compaction, expiry, cleanup.

    The expired forecasts and verdicts go first so that the expiry and the cleanup that follow
    can release their files. Returns the rows deleted from each, None for a table that no
    live run has made yet, which is not an error: the compaction runs either way.
    """
    deleted = Deleted(
        forecasts=(
            delete_expired_forecasts(connection, retention_days, now, alias)
            if forecast_table_exists(connection, alias)
            else None
        ),
        verdicts=(
            delete_expired_verdicts(connection, retention_days, now, alias)
            if verdict_table_exists(connection, alias)
            else None
        ),
    )
    run_maintenance(connection, alias, log)
    if log is not None:
        log(table_sizes(connection, alias))
    return deleted


def reader_grant_statements(schema: str, role: str = READER_ROLE) -> list[str]:
    """The SQL that lets `role` read the DuckLake metadata tables in `schema`.

    Postgres grants are not inherited by tables created later. DuckLake creates
    tables in its metadata schema as it goes (a table of inlined rows per
    table and schema version), so the last statement sets the default for
    what the owner creates from now on, and the second covers what exists.
    Each statement can run again: a grant already given changes nothing.
    """
    schema, role = _identifier(schema), _identifier(role)
    return [
        f"GRANT USAGE ON SCHEMA {schema} TO {role}",
        f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {role}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} GRANT SELECT ON TABLES TO {role}",
    ]


def grant_reader_access() -> None:
    """Give the read-only role its privileges on the catalog, as the catalog's owner.

    Runs against Postgres directly, not through DuckDB's attach, as the owner
    in PG_URI (libpq reads PGPASSWORD and PGSSLMODE from the environment). One transaction:
    all three grants or none. A role that does not exist stops the job with a
    message that says so, because the cluster has not been given it yet (the
    sealed Secret `lake-reader-credentials` is missing) and the operator must
    see that; nothing here creates the role or skips the step.
    """
    uri = _require("PG_URI")
    statements = reader_grant_statements(_require("LAGOM_LAKE_METADATA_SCHEMA"))
    try:
        with psycopg.connect(uri) as connection:
            for statement in statements:
                connection.execute(statement)
    except psycopg.errors.UndefinedObject as error:
        # The same error class names any missing object, so the hint is given
        # only when Postgres says the missing one is this role.
        if f'role "{READER_ROLE}" does not exist' not in str(error):
            raise RuntimeError(redact_secrets(str(error))) from None
        raise RuntimeError(
            f"the role {READER_ROLE} does not exist in the catalog's Postgres: seal its "
            "Secret lake-reader-credentials so CloudNativePG creates it (ADR-0044)"
        ) from None
    except psycopg.Error as error:
        # A failed connection can name the URI; the exception is not chained.
        raise RuntimeError(redact_secrets(str(error))) from None


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"environment variable {name} is not set")
    return value


def _identifier(value: str) -> str:
    """A quoted SQL identifier."""
    return '"' + value.replace('"', '""') + '"'


def _literal(value: str) -> str:
    """A SQL string literal. DuckDB takes no parameters in CREATE SECRET or ATTACH."""
    return "'" + value.replace("'", "''") + "'"


def duckdb_config() -> dict[str, str | bool | int | float | list[str]]:
    """DuckDB's memory limit and spill directory, given when the connection opens.

    LAGOM_DUCKDB_MEMORY_LIMIT is the variable the dbt `lake` target reads, so one
    setting moves both. DuckDB refuses to move its temporary directory once it is
    used, hence the settings at connect time rather than a later SET.
    """
    return {
        "memory_limit": os.environ.get("LAGOM_DUCKDB_MEMORY_LIMIT", DEFAULT_DUCKDB_MEMORY_LIMIT),
        "temp_directory": DUCKDB_TEMP_DIRECTORY,
    }


def attach_lake(alias: str = "lake", *, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    """An in-memory DuckDB with the environment's DuckLake attached.

    `read_only` adds DuckDB's READ_ONLY attach option: the session writes
    nothing to the catalog or the data path, whatever the credentials allow.
    The catalog string is LAGOM_LAKE_CATALOG as it is. In the cluster it holds no
    password: libpq reads PGPASSWORD (ADR-0044).

    Reads the same variables as the dbt `lake` target (data/warehouse/
    profiles.yml), so maintenance and transformation see the same catalog.
    One statement holds the R2 key. `_execute` redacts a credential from an error
    before the exception can reach a log or the alarm.
    """
    connection = duckdb.connect(config=duckdb_config())
    for extension in ("ducklake", "httpfs", "postgres"):
        _execute(connection, f"INSTALL {extension}; LOAD {extension}")
    # An httpfs setting: it exists only once the extension is loaded.
    _execute(connection, f"SET s3_uploader_max_filesize = {_literal(S3_UPLOADER_MAX_FILESIZE)}")
    key_id = _literal(_require("LAGOM_R2_ACCESS_KEY_ID"))
    secret = _literal(_require("LAGOM_R2_SECRET_ACCESS_KEY"))
    endpoint = _literal(_require("LAGOM_R2_ENDPOINT").removeprefix("https://"))
    _execute(
        connection,
        f"CREATE SECRET r2 (TYPE s3, KEY_ID {key_id}, SECRET {secret}, "
        f"ENDPOINT {endpoint}, REGION 'auto', URL_STYLE 'path')",
    )
    catalog = _literal(_require("LAGOM_LAKE_CATALOG"))
    data_path = _literal(_require("LAGOM_LAKE_DATA_PATH"))
    metadata_schema = _literal(_require("LAGOM_LAKE_METADATA_SCHEMA"))
    options = f"DATA_PATH {data_path}, METADATA_SCHEMA {metadata_schema}"
    if read_only:
        options += ", READ_ONLY"
    _execute(connection, f"ATTACH {catalog} AS {alias} ({options})")
    return connection
