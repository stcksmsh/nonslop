"""One small layer over SQLite (the default) and Postgres. The SQL in this package runs unchanged on both."""
import json
import secrets
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from pathlib import Path
from typing import Any

from .config import ConfigProblem

# Text ids are made here and times are seconds since 1970, so neither database needs its own types.
# The first entry of MIGRATIONS. Databases with these tables exist, so neither text changes any more: add an entry.
FIRST = """
CREATE TABLE IF NOT EXISTS kv (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS accounts (
  id TEXT PRIMARY KEY, github_id BIGINT NOT NULL UNIQUE, login TEXT NOT NULL, kind TEXT NOT NULL,
  plan TEXT NOT NULL DEFAULT 'free', settings TEXT NOT NULL DEFAULT '{}',
  model_key TEXT, model_key_hint TEXT,
  stripe_customer TEXT UNIQUE, stripe_subscription TEXT, subscription_status TEXT,
  seats_paid INTEGER NOT NULL DEFAULT 0, period_end DOUBLE PRECISION,
  delete_after DOUBLE PRECISION, created DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS installations (
  id BIGINT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  state TEXT NOT NULL, created DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS repos (
  id BIGINT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  name TEXT NOT NULL, private INTEGER NOT NULL, active INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS repos_account ON repos (account_id);
CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY, github_id BIGINT NOT NULL UNIQUE, login TEXT NOT NULL,
  created DOUBLE PRECISION NOT NULL, last_login DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS memberships (
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  role TEXT NOT NULL, PRIMARY KEY (user_id, account_id));
CREATE TABLE IF NOT EXISTS repo_access (
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  repo_id BIGINT NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
  can_write INTEGER NOT NULL, PRIMARY KEY (user_id, repo_id));
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  csrf TEXT NOT NULL, created DOUBLE PRECISION NOT NULL, expires DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS seats (
  account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  github_id BIGINT NOT NULL, login TEXT NOT NULL, assigned_by TEXT NOT NULL, created DOUBLE PRECISION NOT NULL,
  PRIMARY KEY (account_id, github_id));
CREATE TABLE IF NOT EXISTS deliveries (
  digest TEXT PRIMARY KEY, delivery TEXT UNIQUE, received DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS stripe_events (id TEXT PRIMARY KEY, received DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS pulls (
  repo_id BIGINT NOT NULL REFERENCES repos(id) ON DELETE CASCADE, number INTEGER NOT NULL,
  title TEXT NOT NULL, author_id BIGINT NOT NULL, author TEXT NOT NULL, state TEXT NOT NULL,
  head_sha TEXT NOT NULL, updated DOUBLE PRECISION NOT NULL, PRIMARY KEY (repo_id, number));
CREATE TABLE IF NOT EXISTS reviews (
  id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  repo_id BIGINT NOT NULL REFERENCES repos(id) ON DELETE CASCADE, pr INTEGER NOT NULL,
  title TEXT NOT NULL, author TEXT NOT NULL, head_sha TEXT NOT NULL, base_sha TEXT, cause TEXT NOT NULL,
  state TEXT NOT NULL, reason TEXT, check_run BIGINT, unproven TEXT NOT NULL DEFAULT '[]', notes TEXT NOT NULL DEFAULT '[]',
  key_source TEXT, cost BIGINT NOT NULL DEFAULT 0, seconds DOUBLE PRECISION,
  created DOUBLE PRECISION NOT NULL, finished DOUBLE PRECISION);
CREATE INDEX IF NOT EXISTS reviews_account ON reviews (account_id, created);
CREATE INDEX IF NOT EXISTS reviews_pull ON reviews (repo_id, pr);
CREATE TABLE IF NOT EXISTS bugs (
  id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  repo_id BIGINT NOT NULL REFERENCES repos(id) ON DELETE CASCADE, pr INTEGER NOT NULL,
  review_id TEXT NOT NULL REFERENCES reviews(id) ON DELETE CASCADE, fingerprint TEXT NOT NULL,
  title TEXT NOT NULL, severity TEXT NOT NULL, file TEXT NOT NULL, line INTEGER, why TEXT NOT NULL,
  fix TEXT, proof TEXT NOT NULL, state TEXT NOT NULL, checked_sha TEXT NOT NULL,
  false_alarm INTEGER NOT NULL DEFAULT 0, false_alarm_by TEXT,
  created DOUBLE PRECISION NOT NULL, resolved DOUBLE PRECISION, UNIQUE (repo_id, pr, fingerprint));
CREATE INDEX IF NOT EXISTS bugs_account ON bugs (account_id, created);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  repo_id BIGINT NOT NULL, pr INTEGER NOT NULL, review_id TEXT, payload TEXT NOT NULL, state TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0, run_after DOUBLE PRECISION NOT NULL, lease DOUBLE PRECISION,
  cancel INTEGER NOT NULL DEFAULT 0, error TEXT, created DOUBLE PRECISION NOT NULL,
  started DOUBLE PRECISION, finished DOUBLE PRECISION);
CREATE INDEX IF NOT EXISTS jobs_ready ON jobs (state, run_after);
CREATE INDEX IF NOT EXISTS jobs_pull ON jobs (repo_id, pr);
CREATE TABLE IF NOT EXISTS model_tokens (
  token_hash TEXT PRIMARY KEY, review_id TEXT NOT NULL, account_id TEXT NOT NULL,
  key_source TEXT NOT NULL, model TEXT NOT NULL, cap BIGINT NOT NULL,
  expires DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS usage (
  id TEXT PRIMARY KEY, account_id TEXT NOT NULL, review_id TEXT NOT NULL, key_source TEXT NOT NULL,
  model TEXT NOT NULL, tokens TEXT NOT NULL DEFAULT '{}', cost BIGINT NOT NULL, settled INTEGER NOT NULL,
  created DOUBLE PRECISION NOT NULL);
CREATE INDEX IF NOT EXISTS usage_account ON usage (account_id, created);
CREATE INDEX IF NOT EXISTS usage_review ON usage (review_id);
CREATE TABLE IF NOT EXISTS audit (
  id TEXT PRIMARY KEY, account_id TEXT, actor TEXT NOT NULL, action TEXT NOT NULL,
  detail TEXT NOT NULL, created DOUBLE PRECISION NOT NULL);
CREATE INDEX IF NOT EXISTS audit_account ON audit (account_id, created);
"""
# Money received for a paid period, by Stripe invoice; what a review resolved; the commit of a fork somebody allowed.
SECOND = """
CREATE TABLE payments (
  invoice TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  since DOUBLE PRECISION NOT NULL, until DOUBLE PRECISION NOT NULL, cents BIGINT NOT NULL);
CREATE INDEX payments_account ON payments (account_id, until);
ALTER TABLE reviews ADD COLUMN open_bugs TEXT;
ALTER TABLE pulls ADD COLUMN approved_sha TEXT;
"""
MIGRATIONS = (FIRST, SECOND)
SCHEMA_ROW = "schema"

DEFAULT_SETTINGS = {"on_push": True, "drafts": False, "outside_forks": "ask", "auto_seat": True,
                    "packages": True, "model": "", "review_cap": 0, "retention_days": 0}


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(10)}"


def settings_of(account) -> dict:
    return DEFAULT_SETTINGS | json.loads(account["settings"])


class Database:
    """Each thread gets its own connection; tx() serialises writers that must see each other's rows."""

    def __init__(self, path: Path | None = None, url: str = "") -> None:
        self.path, self.url = path, url
        self.local = threading.local()

    @property
    def postgres(self) -> bool:
        return bool(self.url)

    def connection(self) -> Any:
        conn = getattr(self.local, "conn", None)
        if conn is None or (self.postgres and conn.closed):
            conn = self.local.conn = self.connect()
        return conn

    def connect(self) -> Any:
        if self.postgres:
            # Not installed with SQLite: requirements-postgres.txt adds it.
            import psycopg
            from psycopg.rows import dict_row
            return psycopg.connect(self.url, autocommit=True, row_factory=dict_row, connect_timeout=10)
        if self.path is None:
            raise ValueError("a database needs a path or an address")
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        for pragma in ("journal_mode=WAL", "synchronous=NORMAL", "foreign_keys=ON", "secure_delete=ON"):
            conn.execute(f"PRAGMA {pragma}")
        return conn

    def close(self) -> None:
        conn = getattr(self.local, "conn", None)
        if conn is not None:
            conn.close()
            self.local.conn = None

    def run(self, sql: str, *args):
        return self.connection().execute(sql.replace("?", "%s") if self.postgres else sql, args)

    def one(self, sql: str, *args):
        return self.run(sql, *args).fetchone()

    def all(self, sql: str, *args) -> list:
        return self.run(sql, *args).fetchall()

    def value(self, sql: str, *args) -> Any:
        """The column `v` of the first row, or None."""
        row = self.one(sql, *args)
        return row["v"] if row else None

    @contextmanager
    def tx(self) -> Iterator[None]:
        """One writer at a time, in every process. A nested call joins the transaction that is open."""
        if getattr(self.local, "open", False):
            yield
            return
        self.run("BEGIN" if self.postgres else "BEGIN IMMEDIATE")
        self.local.open = True
        try:
            if self.postgres:
                self.run("SELECT pg_advisory_xact_lock(7012026)")
            yield
            self.run("COMMIT")
        except BaseException:
            if not (self.postgres and self.connection().closed):
                self.run("ROLLBACK")
            raise
        finally:
            self.local.open = False

    def migrate(self) -> None:
        """Brings the database to this version's tables in one step, from any earlier version."""
        with self.tx():
            self.run("CREATE TABLE IF NOT EXISTS kv (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
            version = int(self.get(SCHEMA_ROW) or 0)
            if version > len(MIGRATIONS):
                raise ConfigProblem(f"the database has version {version} and this program knows {len(MIGRATIONS)}: "
                                    "start the newer version, or restore a backup from before the upgrade")
            for script in MIGRATIONS[version:]:
                for statement in filter(str.strip, script.split(";")):
                    self.run(statement)
            self.put(SCHEMA_ROW, str(len(MIGRATIONS)))

    def insert(self, table: str, **values) -> None:
        names = ", ".join(values)
        self.run(f"INSERT INTO {table} ({names}) VALUES ({', '.join('?' * len(values))})", *values.values())

    def get(self, name: str) -> str | None:
        return self.value("SELECT value AS v FROM kv WHERE name = ?", name)

    def put(self, name: str, value: str) -> None:
        self.run("INSERT INTO kv (name, value) VALUES (?, ?) "
                 "ON CONFLICT (name) DO UPDATE SET value = excluded.value", name, value)
