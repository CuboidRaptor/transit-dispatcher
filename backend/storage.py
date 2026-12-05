"""Database access for app data: Postgres when a URL is configured, otherwise a local SQLite file.

Callers write SQL with `?` placeholders and portable types; this module adapts it per database, so
no other file depends on a specific database or driver.
"""

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence


def database_url() -> str | None:
    # DATABASE_URL is the common name; Vercel's Postgres integrations also set POSTGRES_URL.
    return os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL") or None


class Transaction:
    def __init__(self, connection: Any, postgres: bool) -> None:
        self._connection = connection
        self._postgres = postgres

    def _sql(self, sql: str) -> str:
        return sql.replace("?", "%s") if self._postgres else sql

    def _run(self, sql: str, params: Sequence[Any]) -> Any:
        if self._postgres:
            cursor = self._connection.cursor()
            cursor.execute(self._sql(sql), tuple(params))
            return cursor
        return self._connection.execute(sql, tuple(params))

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        return [tuple(row) for row in self._run(sql, params).fetchall()]

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Run a statement and return the number of affected rows."""
        return self._run(sql, params).rowcount

    def insert(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Run an INSERT and return the new row's id (the table must have an `id` column)."""
        return int(self._run(f"{sql} RETURNING id", params).fetchone()[0])


class Database:
    def __init__(self, sqlite_path: Path, url: str | None = None) -> None:
        self.sqlite_path = sqlite_path
        self.url = url
        self._ready = False

    @property
    def postgres(self) -> bool:
        return bool(self.url)

    def _connect(self) -> Any:
        if self.postgres:
            import psycopg  # Only needed when Postgres is configured.

            return psycopg.connect(self.url)
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(self.sqlite_path)

    @contextmanager
    def transaction(self, schema: Sequence[str] = ()) -> Iterator[Transaction]:
        """Commit on success, roll back on error. `schema` statements run once per process;
        `{serial}` in them becomes an auto-increment integer primary key type."""
        connection = self._connect()
        try:
            transaction = Transaction(connection, self.postgres)
            if not self._ready:
                serial = "BIGSERIAL PRIMARY KEY" if self.postgres else "INTEGER PRIMARY KEY"
                for statement in schema:
                    transaction.execute(statement.format(serial=serial))
            yield transaction
            connection.commit()
            self._ready = True
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()
