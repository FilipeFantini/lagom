from datetime import UTC, datetime, timedelta

import duckdb
import psycopg
import pytest

from lagom_orchestration.lake import (
    Deleted,
    _execute,
    _literal,
    attach_lake,
    delete_expired_forecasts,
    forecast_retention_statements,
    forecast_table_exists,
    grant_reader_access,
    maintenance_statements,
    reader_grant_statements,
    retain_and_compact,
    table_has_rows,
    verdict_retention_statements,
    verdict_table_exists,
)


def test_maintenance_runs_merge_then_expiry_then_cleanup() -> None:
    statements = maintenance_statements("lake")
    assert [s.split("(")[0] for s in statements] == [
        "CALL ducklake_merge_adjacent_files",
        "CALL ducklake_expire_snapshots",
        "CALL ducklake_cleanup_old_files",
    ]
    assert "INTERVAL '7 days'" in statements[1]


def test_literal_escapes_quotes() -> None:
    assert _literal("it's") == "'it''s'"


def test_maintenance_quotes_the_alias() -> None:
    assert maintenance_statements("lake")[0] == (
        "CALL ducklake_merge_adjacent_files('lake', max_file_size => 64000000)"
    )
    assert "o''lake" in maintenance_statements("o'lake")[0]


class _Connection:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def execute(self, statement: str) -> None:
        raise self.error


def test_execute_rewrites_an_error_that_contains_a_password() -> None:
    error = RuntimeError(
        'Unable to connect at "postgresql://lagom:s3cret-password@127.0.0.1:5432/lagom"'
    )
    with pytest.raises(RuntimeError, match="127.0.0.1") as raised:
        _execute(_Connection(error), "ATTACH")  # type: ignore[arg-type]
    assert "s3cret-password" not in str(raised.value)
    assert raised.value.__cause__ is None


def test_execute_keeps_an_error_without_a_secret() -> None:
    with pytest.raises(ValueError, match="disk full"):
        _execute(_Connection(ValueError("disk full")), "SELECT 1")  # type: ignore[arg-type]


def test_maintenance_runs_on_a_real_ducklake(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Attach a DuckLake on disk the way a run does, write to it, and maintain it.

    The R2 secret is created but unused: the data path is local.
    """
    from lagom_orchestration.lake import attach_lake, run_maintenance

    for name, value in {
        "HOME": str(tmp_path),  # DuckDB installs its extensions under HOME
        "LAGOM_LAKE_CATALOG": f"ducklake:{tmp_path / 'catalog.ducklake'}",
        "LAGOM_LAKE_DATA_PATH": f"{tmp_path / 'data'}/",
        "LAGOM_LAKE_METADATA_SCHEMA": "main",
        "LAGOM_R2_ACCESS_KEY_ID": "test",
        "LAGOM_R2_SECRET_ACCESS_KEY": "test",
        "LAGOM_R2_ENDPOINT": "https://test.invalid",
    }.items():
        monkeypatch.setenv(name, value)
    connection = attach_lake()
    for value in range(3):
        connection.execute("CREATE TABLE IF NOT EXISTS lake.main.t (v INTEGER)")
        connection.execute(f"INSERT INTO lake.main.t VALUES ({value})")
    logged: list[str] = []
    run_maintenance(connection, log=logged.append)
    assert connection.execute("SELECT count(*) FROM lake.main.t").fetchone() == (3,)
    connection.close()
    # Each statement is named before it runs, so a failure's log says which one it was.
    assert logged == [f"running: {statement}" for statement in maintenance_statements("lake")]


def test_the_merge_leaves_large_files_alone_and_joins_the_small_ones(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """A large file is not rewritten: the merge's work follows the day's files, not the history."""
    import lagom_orchestration.lake as lake

    monkeypatch.setattr(lake, "MERGE_MAX_FILE_SIZE_BYTES", 100_000)
    connection = duckdb.connect()
    connection.execute("INSTALL ducklake; LOAD ducklake")
    connection.execute(
        f"ATTACH 'ducklake:{tmp_path / 'catalog.ducklake'}' AS lake "
        f"(DATA_PATH '{tmp_path / 'data'}/', DATA_INLINING_ROW_LIMIT 0)"
    )
    connection.execute("CREATE TABLE lake.t AS SELECT range AS v FROM range(200000)")
    for _ in range(3):
        connection.execute("INSERT INTO lake.t SELECT range FROM range(100)")

    def files() -> dict[str, int]:
        query = "SELECT data_file, data_file_size_bytes FROM ducklake_list_files('lake', 't')"
        return dict(connection.execute(query).fetchall())

    before = files()
    large = max(before, key=lambda name: before[name])
    assert len(before) == 4 and before[large] > 100_000
    lake.run_maintenance(connection)
    after = files()
    assert len(after) == 2 and large in after
    assert connection.execute("SELECT count(*) FROM lake.t").fetchone() == (200_300,)
    size = lake.table_sizes(connection)
    assert size.startswith("lake size: ") and "t " in size and size.endswith("MB in 2")
    connection.close()


def test_a_failed_attach_does_not_keep_the_catalog_password(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """DuckDB 1.5.6 echoes the catalog URI. The password must not survive the error."""
    from lagom_orchestration.lake import attach_lake

    for name, value in {
        "HOME": str(tmp_path),
        "LAGOM_LAKE_CATALOG": (
            "ducklake:postgres:postgresql://lagom:s3cret-password@127.0.0.1:1/lagom"
        ),
        "LAGOM_LAKE_DATA_PATH": f"{tmp_path / 'data'}/",
        "LAGOM_LAKE_METADATA_SCHEMA": "main",
        "LAGOM_R2_ACCESS_KEY_ID": "AKIAtestkey",
        "LAGOM_R2_SECRET_ACCESS_KEY": "supersecretvalue",
        "LAGOM_R2_ENDPOINT": "https://test.invalid",
    }.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError) as raised:
        attach_lake()
    text = str(raised.value)
    assert "s3cret-password" not in text
    assert "supersecretvalue" not in text
    assert "AKIAtestkey" not in text
    assert "127.0.0.1" in text
    assert raised.value.__cause__ is None


def test_reader_grants_cover_what_exists_and_what_is_created_later() -> None:
    assert reader_grant_statements("ducklake") == [
        'GRANT USAGE ON SCHEMA "ducklake" TO "lake_reader"',
        'GRANT SELECT ON ALL TABLES IN SCHEMA "ducklake" TO "lake_reader"',
        'ALTER DEFAULT PRIVILEGES IN SCHEMA "ducklake" GRANT SELECT ON TABLES TO "lake_reader"',
    ]


def test_reader_grants_quote_their_identifiers() -> None:
    assert 'SCHEMA "a""b"' in reader_grant_statements('a"b')[0]


class _Postgres:
    """Stands in for psycopg.connect: records statements, fails on request."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.statements: list[str] = []
        self.uri = ""

    def connect(self, uri: str) -> "_Postgres":
        self.uri = uri
        return self

    def __enter__(self) -> "_Postgres":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, statement: str) -> None:
        if self.error:
            raise self.error
        self.statements.append(statement)


@pytest.fixture
def postgres(monkeypatch) -> _Postgres:  # type: ignore[no-untyped-def]
    fake = _Postgres()
    monkeypatch.setattr("lagom_orchestration.lake.psycopg.connect", fake.connect)
    monkeypatch.setenv("PG_URI", "postgresql://lagom@postgres-rw:5432/lagom")
    monkeypatch.setenv("LAGOM_LAKE_METADATA_SCHEMA", "ducklake")
    return fake


def test_grant_reader_access_runs_the_grants_as_the_owner(postgres: _Postgres) -> None:
    grant_reader_access()
    assert postgres.uri == "postgresql://lagom@postgres-rw:5432/lagom"
    assert postgres.statements == reader_grant_statements("ducklake")


def test_grant_reader_access_fails_loudly_when_the_role_does_not_exist(
    postgres: _Postgres,
) -> None:
    postgres.error = psycopg.errors.UndefinedObject('role "lake_reader" does not exist')
    with pytest.raises(RuntimeError, match="lake_reader does not exist.*lake-reader-credentials"):
        grant_reader_access()


def test_grant_reader_access_blames_the_role_only_when_it_is_missing(postgres: _Postgres) -> None:
    postgres.error = psycopg.errors.UndefinedObject('type "ducklake_thing" does not exist')
    with pytest.raises(RuntimeError, match='type "ducklake_thing" does not exist') as raised:
        grant_reader_access()
    assert "lake-reader-credentials" not in str(raised.value)


def test_grant_reader_access_does_not_swallow_other_errors(postgres: _Postgres) -> None:
    postgres.error = psycopg.errors.InvalidSchemaName('schema "ducklake" does not exist')
    with pytest.raises(RuntimeError, match='schema "ducklake" does not exist'):
        grant_reader_access()


def test_grant_reader_access_keeps_the_password_out_of_an_error(postgres: _Postgres) -> None:
    postgres.error = psycopg.OperationalError(
        'connection failed for "postgresql://lagom:s3cret-password@postgres-rw:5432/lagom"'
    )
    with pytest.raises(RuntimeError, match="postgres-rw") as raised:
        grant_reader_access()
    assert "s3cret-password" not in str(raised.value)
    assert raised.value.__cause__ is None


def test_grant_reader_access_needs_the_owner_uri(postgres: _Postgres, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.delenv("PG_URI")
    with pytest.raises(RuntimeError, match="PG_URI is not set"):
        grant_reader_access()


class _Recorder:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, statement: str) -> None:
        self.statements.append(statement)

    def close(self) -> None:
        return None


def _lake_env(monkeypatch, catalog: str) -> None:  # type: ignore[no-untyped-def]
    for name, value in {
        "LAGOM_LAKE_CATALOG": catalog,
        "LAGOM_LAKE_DATA_PATH": "data/",
        "LAGOM_LAKE_METADATA_SCHEMA": "ducklake",
        "LAGOM_R2_ACCESS_KEY_ID": "test",
        "LAGOM_R2_SECRET_ACCESS_KEY": "test",
        "LAGOM_R2_ENDPOINT": "https://test.invalid",
    }.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize(("read_only", "option"), [(False, False), (True, True)])
def test_attach_adds_the_read_only_option_only_when_asked(  # type: ignore[no-untyped-def]
    monkeypatch, read_only: bool, option: bool
) -> None:
    recorder = _Recorder()
    monkeypatch.setattr("lagom_orchestration.lake.duckdb.connect", lambda config: recorder)
    # The cluster's string: libpq reads the password from PGPASSWORD (ADR-0044).
    _lake_env(monkeypatch, "ducklake:postgres:host=postgres-rw dbname=lagom user=lake_reader")
    from lagom_orchestration.lake import attach_lake

    attach_lake(read_only=read_only)
    attach = recorder.statements[-1]
    assert attach.startswith("ATTACH 'ducklake:postgres:host=postgres-rw dbname=lagom")
    assert attach.endswith(", READ_ONLY)") is option
    assert "password" not in attach.lower()


def test_a_read_only_attach_cannot_write(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """On a real DuckLake: the first session creates it, the second only reads."""
    import duckdb

    from lagom_orchestration.lake import attach_lake

    monkeypatch.setenv("HOME", str(tmp_path))
    _lake_env(monkeypatch, f"ducklake:{tmp_path / 'catalog.ducklake'}")
    monkeypatch.setenv("LAGOM_LAKE_DATA_PATH", f"{tmp_path / 'data'}/")
    monkeypatch.setenv("LAGOM_LAKE_METADATA_SCHEMA", "main")
    writer = attach_lake()
    writer.execute("CREATE TABLE lake.main.t (v INTEGER)")
    writer.execute("INSERT INTO lake.main.t VALUES (1)")
    writer.close()
    reader = attach_lake(read_only=True)
    assert reader.execute("SELECT count(*) FROM lake.main.t").fetchone() == (1,)
    with pytest.raises(duckdb.Error):
        reader.execute("INSERT INTO lake.main.t VALUES (2)")
    with pytest.raises(duckdb.Error):
        reader.execute("CREATE TABLE lake.main.u (v INTEGER)")
    reader.close()


# ---------------------------------------------------------------- forecast retention

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


@pytest.fixture
def local_lake(tmp_path, monkeypatch):  # type: ignore[no-untyped-def]
    """The environment of a run, pointing at a DuckLake on disk (the R2 secret is unused)."""
    for name, value in {
        "HOME": str(tmp_path),  # DuckDB installs its extensions under HOME
        "LAGOM_LAKE_CATALOG": f"ducklake:{tmp_path / 'catalog.ducklake'}",
        "LAGOM_LAKE_DATA_PATH": f"{tmp_path / 'data'}/",
        "LAGOM_LAKE_METADATA_SCHEMA": "main",
        "LAGOM_R2_ACCESS_KEY_ID": "test",
        "LAGOM_R2_SECRET_ACCESS_KEY": "test",
        "LAGOM_R2_ENDPOINT": "https://test.invalid",
    }.items():
        monkeypatch.setenv(name, value)
    return tmp_path


def _forecast_table(connection, issues):  # type: ignore[no-untyped-def]
    """bronze.open_meteo_forecast with two rows per issue, issued `days` before NOW."""
    connection.execute("CREATE SCHEMA IF NOT EXISTS lake.bronze")
    connection.execute(
        "CREATE TABLE lake.bronze.open_meteo_forecast "
        "(city_id VARCHAR, valid_at TIMESTAMPTZ, issued_at TIMESTAMPTZ, temperature_2m DOUBLE)"
    )
    for days in issues:
        issued = NOW - timedelta(days=days)
        for city in ("delhi", "madrid"):
            connection.execute(
                "INSERT INTO lake.bronze.open_meteo_forecast VALUES (?, ?, ?, 20.0)",
                [city, issued + timedelta(hours=1), issued],
            )


def _issues(connection):  # type: ignore[no-untyped-def]
    return sorted(
        (NOW - issued).days
        for (issued,) in connection.execute(
            "SELECT DISTINCT issued_at FROM lake.bronze.open_meteo_forecast"
        ).fetchall()
    )


def test_the_retention_statements_share_one_cut_off() -> None:
    count, delete = forecast_retention_statements(7, NOW)

    assert count.startswith('SELECT count(*) FROM "lake"."bronze"."open_meteo_forecast" WHERE ')
    assert delete.startswith('DELETE FROM "lake"."bronze"."open_meteo_forecast" WHERE ')
    # 2026-11-21 12:00 UTC, as a literal: the two statements cannot see different instants.
    cutoff = "\"issued_at\" < '2026-11-21T12:00:00+00:00'::TIMESTAMPTZ"
    assert count.endswith(cutoff) and delete.endswith(cutoff)


def test_the_verdict_retention_has_the_forecasts_cut_off_on_the_verdicts_table() -> None:
    """Verdicts and forecasts leave together: the same instant, the issue's time."""
    count, delete = verdict_retention_statements(7, NOW)

    assert count == (
        'SELECT count(*) FROM "lake"."gold"."endurance_verdict_by_issue" '
        "WHERE \"issued_at\" < '2026-11-21T12:00:00+00:00'::TIMESTAMPTZ"
    )
    assert delete.startswith('DELETE FROM "lake"."gold"."endurance_verdict_by_issue" WHERE ')
    assert "endurance_verdict_kept" not in count + delete
    assert [s.split(" WHERE ")[1] for s in forecast_retention_statements(7, NOW)] == [
        s.split(" WHERE ")[1] for s in (count, delete)
    ]


@pytest.mark.parametrize("days", [0, -7, 1.5, True, "7"])
def test_a_retention_that_is_not_a_positive_number_of_days_is_refused(days) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValueError, match="retention_days"):
        forecast_retention_statements(days, NOW)


def test_the_retention_needs_a_timezone_aware_now() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        forecast_retention_statements(7, datetime(2026, 11, 28, 12, 0))


def test_forecasts_older_than_the_retention_are_deleted_and_the_rest_stay(local_lake) -> None:  # type: ignore[no-untyped-def]
    connection = attach_lake()
    _forecast_table(connection, issues=[10, 8, 7, 6, 1, 0])

    assert forecast_table_exists(connection)
    deleted = delete_expired_forecasts(connection, 7, NOW)

    # Two rows (two cities) in each of the issues 10 and 8 days old; 7 days is the edge, kept.
    assert deleted == 4
    assert _issues(connection) == [0, 1, 6, 7]
    connection.close()


def test_a_second_run_deletes_nothing_more(local_lake) -> None:  # type: ignore[no-untyped-def]
    connection = attach_lake()
    _forecast_table(connection, issues=[30, 20, 5])

    first = delete_expired_forecasts(connection, 7, NOW)
    after_first = connection.execute(
        "SELECT count(*) FROM lake.bronze.open_meteo_forecast"
    ).fetchone()
    second = delete_expired_forecasts(connection, 7, NOW)
    after_second = connection.execute(
        "SELECT count(*) FROM lake.bronze.open_meteo_forecast"
    ).fetchone()

    assert (first, second) == (4, 0)
    assert after_first == after_second == (2,)
    connection.close()


def test_a_longer_retention_keeps_what_a_shorter_one_deletes(local_lake) -> None:  # type: ignore[no-untyped-def]
    """Prod keeps 30 days and dev 7: the same table, the same data, another cut-off."""
    connection = attach_lake()
    _forecast_table(connection, issues=[40, 29, 8, 2])

    delete_expired_forecasts(connection, 30, NOW)

    assert _issues(connection) == [2, 8, 29]
    connection.close()


def test_the_forecast_table_is_found_only_when_it_exists(local_lake) -> None:  # type: ignore[no-untyped-def]
    connection = attach_lake()
    assert not forecast_table_exists(connection)
    connection.execute("CREATE SCHEMA lake.bronze")
    assert not forecast_table_exists(connection)
    _forecast_table(connection, issues=[1])
    assert forecast_table_exists(connection)
    connection.close()


def test_the_verdict_table_is_found_only_when_it_exists(local_lake) -> None:  # type: ignore[no-untyped-def]
    connection = attach_lake()
    assert not verdict_table_exists(connection)
    connection.execute("CREATE SCHEMA lake.gold")
    connection.execute("CREATE TABLE lake.gold.endurance_verdict_kept (issued_at TIMESTAMPTZ)")
    assert not verdict_table_exists(connection)  # its sibling is not the table
    connection.execute("CREATE TABLE lake.gold.endurance_verdict_by_issue (issued_at TIMESTAMPTZ)")
    assert verdict_table_exists(connection)
    connection.close()


def test_deleting_from_a_missing_table_fails_loudly(local_lake) -> None:  # type: ignore[no-untyped-def]
    connection = attach_lake()
    with pytest.raises(duckdb.Error):
        delete_expired_forecasts(connection, 7, NOW)
    connection.close()


def test_the_nightly_maintenance_deletes_the_expired_forecasts_and_then_compacts(  # type: ignore[no-untyped-def]
    local_lake,
) -> None:
    connection = attach_lake()
    _forecast_table(connection, issues=[10, 3, 0])
    connection.execute("CREATE TABLE lake.main.t (v INTEGER)")
    connection.execute("INSERT INTO lake.main.t VALUES (1)")

    first = retain_and_compact(connection, 7, NOW)
    second = retain_and_compact(connection, 7, NOW)  # idempotent: nothing more to delete

    # No verdict table here: its count is None, not 0.
    assert (first, second) == (Deleted(2, None), Deleted(0, None))
    assert _issues(connection) == [0, 3]
    assert connection.execute("SELECT count(*) FROM lake.main.t").fetchone() == (1,)
    connection.close()


def test_the_nightly_maintenance_still_compacts_when_no_forecast_table_exists_yet(  # type: ignore[no-untyped-def]
    local_lake,
) -> None:
    connection = attach_lake()
    connection.execute("CREATE TABLE lake.main.t (v INTEGER)")
    connection.execute("INSERT INTO lake.main.t VALUES (1)")

    assert retain_and_compact(connection, 7, NOW) == Deleted(None, None)
    assert connection.execute("SELECT count(*) FROM lake.main.t").fetchone() == (1,)
    connection.close()


def test_a_table_has_rows_only_once_something_is_in_it(local_lake) -> None:  # type: ignore[no-untyped-def]
    connection = attach_lake()
    assert not table_has_rows(connection, "bronze", "open_meteo_air_quality")  # no schema
    connection.execute("CREATE SCHEMA lake.bronze")
    assert not table_has_rows(connection, "bronze", "open_meteo_air_quality")  # no table
    connection.execute("CREATE TABLE lake.bronze.open_meteo_air_quality (city_id VARCHAR)")
    assert not table_has_rows(connection, "bronze", "open_meteo_air_quality")  # no row
    connection.execute("INSERT INTO lake.bronze.open_meteo_air_quality VALUES ('delhi')")
    assert table_has_rows(connection, "bronze", "open_meteo_air_quality")
    connection.close()


def test_the_asset_asks_the_lake_it_writes_to_whether_air_quality_has_rows(  # type: ignore[no-untyped-def]
    local_lake,
) -> None:
    """The real lookup, on a DuckLake on disk, with the pipeline's own table name."""
    from data.sources.open_meteo import assets

    attach_lake().close()  # the catalog of an environment exists long before its first load
    assert assets._air_quality_loaded() is False
    connection = attach_lake()
    connection.execute("CREATE SCHEMA lake.bronze")
    connection.execute("CREATE TABLE lake.bronze.open_meteo_air_quality (city_id VARCHAR)")
    connection.execute("INSERT INTO lake.bronze.open_meteo_air_quality VALUES ('delhi')")
    connection.close()
    assert assets._air_quality_loaded() is True


def test_attach_limits_duckdb_memory_and_spills_to_tmp(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """The maintenance connection is sized for a run Pod, like the dbt `lake` target."""
    from lagom_orchestration.lake import attach_lake

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("LAGOM_DUCKDB_MEMORY_LIMIT", raising=False)
    _lake_env(monkeypatch, f"ducklake:{tmp_path / 'catalog.ducklake'}")
    monkeypatch.setenv("LAGOM_LAKE_DATA_PATH", f"{tmp_path / 'data'}/")
    monkeypatch.setenv("LAGOM_LAKE_METADATA_SCHEMA", "main")
    connection = attach_lake()
    settings = dict(
        connection.execute(
            "SELECT name, value FROM duckdb_settings() "
            "WHERE name IN ('memory_limit', 'temp_directory', 's3_uploader_max_filesize')"
        ).fetchall()
    )
    connection.close()
    assert settings["memory_limit"] == "244.1 MiB"  # 256 MB as DuckDB prints it
    assert settings["temp_directory"] == "/tmp/duckdb"
    # 5 MiB upload parts, not the default 76.5 MiB that ran the compaction out of memory.
    assert settings["s3_uploader_max_filesize"] == "50GB"


def test_the_memory_limit_follows_the_variable_dbt_reads(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from lagom_orchestration.lake import duckdb_config

    monkeypatch.setenv("LAGOM_DUCKDB_MEMORY_LIMIT", "512MB")
    assert duckdb_config()["memory_limit"] == "512MB"
