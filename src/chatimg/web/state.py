"""Local login throttling and usage bounds, using the existing Web database."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import sqlite3
import time


class StateError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class WebState:

    def __init__(self, path: str | Path, session_ttl: int = 1209600):
        self.path = Path(path).absolute()
        self.session_ttl = session_ttl
        if type(session_ttl) is not int or session_ttl <= 0:
            raise ValueError("session_ttl must be positive")
        if any(p.is_symlink() for p in (self.path, *self.path.parents)):
            raise ValueError("Web state must not use a symlink path")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path.parent.chmod(0o700)
        try:
            descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        except FileExistsError:
            if not self.path.is_file():
                raise ValueError("Web state path is not a regular file") from None
        else:
            os.close(descriptor)
        self.path.chmod(0o600)
        with self.connection() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS login_failures(client_hash TEXT NOT NULL, at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS login_window ON login_failures(client_hash,at);
                CREATE TABLE IF NOT EXISTS studio_usage(
                    owner TEXT NOT NULL, day TEXT NOT NULL, submitted INTEGER NOT NULL,
                    PRIMARY KEY(owner,day));
            """)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def login_allowed(self, client: str) -> bool:
        with self.connection() as db:
            db.execute("DELETE FROM login_failures WHERE at < ?", (time.time() - 300,))
            count = db.execute("SELECT count(*) FROM login_failures WHERE client_hash=?", (_hash(client),)).fetchone()[0]
        return count < 8

    def login_failure(self, client: str) -> None:
        with self.connection() as db:
            db.execute("INSERT INTO login_failures VALUES(?,?)", (_hash(client), time.time()))

    def clear_login_failures(self, client: str) -> None:
        with self.connection() as db:
            db.execute("DELETE FROM login_failures WHERE client_hash=?", (_hash(client),))

    def consume(self, owner: str, limit: int) -> None:
        """Reserve before dispatch. An upstream timeout can still incur a charge."""
        day = time.strftime("%Y-%m-%d", time.gmtime())
        with self.connection() as db:
            db.execute("DELETE FROM studio_usage WHERE day < ?", (day,))
            db.execute("INSERT OR IGNORE INTO studio_usage VALUES(?,?,0)", (owner, day))
            result = db.execute(
                "UPDATE studio_usage SET submitted=submitted+1 WHERE owner=? AND day=? AND submitted<?",
                (owner, day, limit),
            )
            if not result.rowcount:
                raise StateError("quota", "今日扩展通道与改图次数已用完。", 429)
