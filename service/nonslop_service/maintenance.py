"""Forgetting and remembering: retention, deletion of accounts, export, backups and restoring them."""
import json
import logging
import os
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path

from .api import ApiError
from .config import Config, ConfigProblem
from .core import DAY, Service
from .crypto import Vault
from .db import Database, settings_of
from .github import APP_ROW
from .webhooks import gone

log = logging.getLogger(__name__)
JOB_DAYS = 30
RECORD_DAYS = 400  # a year of bills and of the audit log, and then some
EXPORTED = {"repos": "name", "seats": "created", "reviews": "created", "bugs": "created", "usage": "created",
            "audit": "created"}
PRIVATE = ("model_key", "stripe_customer", "stripe_subscription")


# Deletion

def delete_account(service: Service, billing, account) -> None:
    """Payment ends first, then the app's access, then the data. A failure before the last step is tried again."""
    billing.cancel(account)
    installations = service.db.all("SELECT id, state FROM installations WHERE account_id = ?", account["id"])
    for row in installations:
        if row["state"] != "deleted" and service.github.app():
            try:
                service.github.as_app().call("DELETE", f"/app/installations/{row['id']}")
            except ApiError as error:
                if error.status != 404:
                    raise
    with service.db.tx():
        for row in installations:  # a late or repeated delivery must not bring the account back
            service.db.put(gone(row["id"]), str(time.time()))
        # What it cost the service still counts towards the service's daily limit, but no longer says whose it was.
        service.db.run("UPDATE usage SET account_id = '', review_id = '' WHERE account_id = ? "
                       "AND key_source = 'service'", account["id"])
        for table in ("usage", "audit", "model_tokens"):
            service.db.run(f"DELETE FROM {table} WHERE account_id = ?", account["id"])
        service.db.run("DELETE FROM accounts WHERE id = ?", account["id"])


def delete_due(service: Service, billing) -> int:
    done = 0
    for account in service.db.all("SELECT * FROM accounts WHERE delete_after <= ?", time.time()):
        try:
            delete_account(service, billing, account)
            done += 1
        except ApiError as error:
            log.warning("account %s is not deleted yet: %s", account["id"], error)
    return done


def refresh_plans(service: Service, billing) -> None:
    for account in service.db.all("SELECT * FROM accounts WHERE stripe_customer IS NOT NULL"):
        try:
            billing.refresh(account)
        except ApiError as error:
            log.warning("the plan of account %s could not be checked: %s", account["id"], error)
    try:
        billing.look_after()
    except ApiError as error:
        log.warning("the payments of deleted accounts could not be checked: %s", error)


def keep_days(service: Service, account) -> int:
    allowed, wanted = service.config.plan(account["plan"]).retention_days, settings_of(account)["retention_days"]
    return min(allowed, wanted) if wanted else allowed


def purge(service: Service) -> None:
    """Drops what is past its time. A false alarm goes with its review, and then its bug may be reported again."""
    db, now = service.db, time.time()
    for account in db.all("SELECT * FROM accounts"):
        old = now - keep_days(service, account) * DAY
        db.run("DELETE FROM reviews WHERE account_id = ? AND created < ? AND state NOT IN ('queued', 'running')",
               account["id"], old)
        db.run("DELETE FROM pulls WHERE updated < ? AND repo_id IN (SELECT id FROM repos WHERE account_id = ?) AND NOT "
               "EXISTS (SELECT 1 FROM reviews WHERE reviews.repo_id = pulls.repo_id AND reviews.pr = pulls.number)",
               old, account["id"])
    db.run("DELETE FROM jobs WHERE finished < ?", now - JOB_DAYS * DAY)
    db.run("DELETE FROM model_tokens WHERE expires < ?", now)
    db.run("DELETE FROM sessions WHERE expires < ?", now)
    db.run("DELETE FROM users WHERE id NOT IN (SELECT user_id FROM memberships) "
           "AND id NOT IN (SELECT user_id FROM sessions)")
    for table, column in (("deliveries", "received"), ("stripe_events", "received"), ("usage", "created"),
                          ("audit", "created")):
        db.run(f"DELETE FROM {table} WHERE {column} < ?", now - RECORD_DAYS * DAY)


def export(service: Service, account) -> dict:
    """All the service holds about an account, without its secrets."""
    kept = {name: value for name, value in dict(account).items() if name not in PRIVATE}
    return {"account": kept | {"settings": settings_of(account)}, **{
        table: [dict(row) for row in service.db.all(f"SELECT * FROM {table} WHERE account_id = ? ORDER BY {order}",
                                                    account["id"])] for table, order in EXPORTED.items()}}


# Backups

def copy_database(source: Path, target: Path) -> None:
    """SQLite's own copy, which is whole even while others write; then a check that the copy can be read."""
    os.close(os.open(target, os.O_WRONLY | os.O_CREAT, 0o600))
    reading, writing = sqlite3.connect(source), sqlite3.connect(target, timeout=30)
    try:
        reading.backup(writing)
        if (found := writing.execute("PRAGMA integrity_check").fetchone()[0]) != "ok":
            raise ConfigProblem(f"{target} is damaged: {found}")
    finally:
        reading.close()
        writing.close()


def backup(config: Config) -> Path:
    if config.database_url:
        raise ConfigProblem("this service runs on Postgres: back it up with pg_dump")
    folder = config.data / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    target = folder / f"service-{datetime.now(UTC):%Y%m%d-%H%M%S-%f}.db"
    draft = target.with_suffix(".part")
    for old in folder.glob("*.part*"):  # of a backup that was killed
        if old.stat().st_mtime < time.time() - 3600:
            old.unlink(missing_ok=True)
    try:
        copy_database(config.data / "service.db", draft)
        return draft.rename(target)
    finally:
        for left in folder.glob(f"{draft.name}*"):  # a copy that failed holds customers' data as well
            left.unlink()


def daily_backup(service: Service) -> None:
    config = service.config
    if config.database_url or not config.backup_keep:
        return
    backup(config)
    for old in sorted((config.data / "backups").glob("service-*.db"))[:-config.backup_keep]:
        old.unlink()


def restore(config: Config, vault: Vault, file: Path) -> list[str]:
    """Puts a backup in place of the database and returns what the operator should know.

    Accounts deleted since the backup stay deleted, and everybody has to sign in again.
    """
    if config.database_url:
        raise ConfigProblem("this service runs on Postgres: restore it with pg_restore")
    live = config.data / "service.db"
    try:
        with sqlite3.connect(f"{file.resolve().as_uri()}?mode=ro", uri=True) as conn:
            fine = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok" and \
                conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name IN ('accounts', 'kv', 'jobs')").fetchone()[0] == 3
        conn.close()
    except sqlite3.Error as error:
        raise ConfigProblem(f"{file} is not a backup of this service: {error}") from error
    if not fine:
        raise ConfigProblem(f"{file} is not a whole backup of this service")
    notes, deleted = [], []
    if live.exists():
        notes.append(f"the database before this is in {backup(config)}")
        before = Database(live)
        deleted = before.all("SELECT name, value FROM kv WHERE name LIKE 'gone:%'")
        before.close()
    copy_database(file, live)
    db = Database(live)
    db.migrate()
    with db.tx():
        db.run("DELETE FROM sessions")
        db.run("DELETE FROM model_tokens")
        for row in deleted:
            db.put(row["name"], row["value"])
            db.run("UPDATE accounts SET delete_after = 0 WHERE id IN (SELECT account_id FROM installations WHERE id = ?)",
                   int(row["name"].partition(":")[2]))
    again = db.value("SELECT COUNT(*) AS v FROM accounts WHERE delete_after = 0")
    if again:
        notes.append(f"{again} accounts deleted since the backup are deleted again within minutes")
    if sealed := db.get(APP_ROW):
        try:
            json.loads(vault.open(sealed, APP_ROW))
        except ConfigProblem as problem:
            notes.append(f"the master key does not fit this backup ({problem}): put the old key back")
    db.close()
    return notes
