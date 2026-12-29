"""SQLite storage for ScreenGuard Plus (Tier 1 companion)."""

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager

_lock = threading.Lock()


def get_db_path() -> str:
    return os.environ.get("SGP_DB_PATH", os.path.join(os.getcwd(), "data", "screenguard_plus.db"))


@contextmanager
def connect(db_path: str | None = None):
    path = db_path or get_db_path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: str | None = None):
    with _lock, connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chore_bank (
                profile_id TEXT PRIMARY KEY,
                balance_minutes INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chore_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id TEXT NOT NULL,
                delta_minutes INTEGER NOT NULL,
                reason TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS focus_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id TEXT NOT NULL,
                name TEXT NOT NULL,
                days TEXT NOT NULL DEFAULT '1,2,3,4,5',
                start_hhmm TEXT NOT NULL,
                end_hhmm TEXT NOT NULL,
                domains TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                active INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS vacations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id TEXT NOT NULL,
                reason TEXT NOT NULL,
                end_at INTEGER NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS usage_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                snap_date TEXT NOT NULL,
                profile_id TEXT NOT NULL,
                profile_name TEXT NOT NULL,
                used_seconds INTEGER NOT NULL DEFAULT 0,
                remaining_seconds INTEGER NOT NULL DEFAULT 0,
                limit_seconds INTEGER NOT NULL DEFAULT 0,
                is_locked INTEGER NOT NULL DEFAULT 0,
                captured_at INTEGER NOT NULL,
                UNIQUE(snap_date, profile_id)
            );

            CREATE TABLE IF NOT EXISTS rollover_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                roll_date TEXT NOT NULL,
                profile_id TEXT NOT NULL,
                carried_minutes INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                UNIQUE(roll_date, profile_id)
            );

            CREATE TABLE IF NOT EXISTS event_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                target TEXT NOT NULL DEFAULT '',
                details TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL
            );
            """
        )


def get_setting(key: str, default: str = "") -> str:
    with connect() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default


def set_setting(key: str, value: str):
    with _lock, connect() as conn:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )


def get_all_settings() -> dict:
    with connect() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        return {r["key"]: r["value"] for r in rows}


def get_state(key: str, default=None):
    with connect() as conn:
        row = conn.execute("SELECT value FROM event_state WHERE key = ?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except Exception:
            return row["value"]


def set_state(key: str, value):
    now = int(time.time())
    with _lock, connect() as conn:
        conn.execute(
            "INSERT INTO event_state(key, value, updated_at) VALUES(?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, json.dumps(value), now),
        )


def log_audit(actor: str, action: str, target: str = "", details: str = ""):
    with _lock, connect() as conn:
        conn.execute(
            "INSERT INTO audit_log(actor, action, target, details, created_at) VALUES(?, ?, ?, ?, ?)",
            (actor, action, target, details, int(time.time())),
        )


def adjust_chore_bank(profile_id: str, delta_minutes: int, reason: str) -> int:
    now = int(time.time())
    with _lock, connect() as conn:
        row = conn.execute(
            "SELECT balance_minutes FROM chore_bank WHERE profile_id = ?", (profile_id,)
        ).fetchone()
        current = int(row["balance_minutes"]) if row else 0
        new_bal = max(0, current + int(delta_minutes))
        conn.execute(
            "INSERT INTO chore_bank(profile_id, balance_minutes, updated_at) VALUES(?, ?, ?) "
            "ON CONFLICT(profile_id) DO UPDATE SET balance_minutes = excluded.balance_minutes, updated_at = excluded.updated_at",
            (profile_id, new_bal, now),
        )
        conn.execute(
            "INSERT INTO chore_log(profile_id, delta_minutes, reason, created_at) VALUES(?, ?, ?, ?)",
            (profile_id, int(delta_minutes), reason, now),
        )
        return new_bal


def get_chore_balances() -> dict[str, int]:
    with connect() as conn:
        rows = conn.execute("SELECT profile_id, balance_minutes FROM chore_bank").fetchall()
        return {r["profile_id"]: int(r["balance_minutes"]) for r in rows}


def get_chore_log(limit: int = 50) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM chore_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]


def save_usage_snapshot(
    snap_date: str,
    profile_id: str,
    profile_name: str,
    used_seconds: int,
    remaining_seconds: int,
    limit_seconds: int,
    is_locked: bool,
):
    now = int(time.time())
    with _lock, connect() as conn:
        conn.execute(
            """
            INSERT INTO usage_snapshots(
                snap_date, profile_id, profile_name,
                used_seconds, remaining_seconds, limit_seconds, is_locked, captured_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(snap_date, profile_id) DO UPDATE SET
                profile_name = excluded.profile_name,
                used_seconds = MAX(usage_snapshots.used_seconds, excluded.used_seconds),
                remaining_seconds = excluded.remaining_seconds,
                limit_seconds = excluded.limit_seconds,
                is_locked = excluded.is_locked,
                captured_at = excluded.captured_at
            """,
            (
                snap_date,
                profile_id,
                profile_name,
                int(used_seconds),
                int(remaining_seconds),
                int(limit_seconds),
                1 if is_locked else 0,
                now,
            ),
        )
