from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    tg_id       INTEGER PRIMARY KEY,
    username    TEXT DEFAULT '',
    first_name  TEXT DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'pending',   -- pending | approved | banned
    role        TEXT NOT NULL DEFAULT 'user',      -- user | admin
    daily_extracts INTEGER,                        -- NULL = use global default
    daily_sends    INTEGER,
    note        TEXT DEFAULT '',
    created_at  TEXT NOT NULL,
    approved_at TEXT
);

CREATE TABLE IF NOT EXISTS usage (
    tg_id     INTEGER NOT NULL,
    day       TEXT NOT NULL,
    extracts  INTEGER NOT NULL DEFAULT 0,
    sends     INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (tg_id, day)
);

CREATE TABLE IF NOT EXISTS creds (
    tg_id      INTEGER NOT NULL,
    adapter_id TEXT NOT NULL,
    payload    TEXT NOT NULL,        -- encrypted json
    created_at TEXT NOT NULL,
    PRIMARY KEY (tg_id, adapter_id)
);

CREATE TABLE IF NOT EXISTS jobs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    tg_id      INTEGER NOT NULL,
    course     TEXT NOT NULL,
    cursor     INTEGER NOT NULL DEFAULT 0,
    status     TEXT NOT NULL DEFAULT 'new',   -- new | running | done | stopped
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    tg_id   INTEGER,
    kind    TEXT NOT NULL,
    detail  TEXT DEFAULT '',
    at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_usage_day ON usage(day);
CREATE INDEX IF NOT EXISTS idx_events_at ON events(at);
"""

DEFAULT_SETTINGS: dict[str, str] = {
    "require_approval": "true",
    "public_mode": "true",
    "max_upload_mb": "49",
    "default_daily_extracts": "10",
    "default_daily_sends": "30",
    "series_enabled": "true",
    "auto_series": "false",      # start sending files right after extraction without asking
    "host_only": "false",        # only admins may extract (whitelabel / invite mode)
}


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class Database:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._conn: Optional[aiosqlite.Connection] = None
        self._lock = asyncio.Lock()

    async def connect(self, overrides: dict[str, str] | None = None) -> None:
        """Create the schema and seed settings.

        Values in ``overrides`` (usually from .env) win on first run only; after that the
        admin panel edits rows directly and restarts never overwrite them.
        """
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.executescript(SCHEMA)

        seed = {**DEFAULT_SETTINGS, **(overrides or {})}
        for key, val in seed.items():
            await self._conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (key, str(val))
            )
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    # ---------- low level ----------
    async def fetch_all(self, sql: str, params: Iterable = ()) -> list[sqlite3.Row]:
        assert self._conn is not None
        async with self._lock:
            cur = await self._conn.execute(sql, tuple(params))
            rows = await cur.fetchall()
            await cur.close()
            return list(rows)

    async def fetch_one(self, sql: str, params: Iterable = ()) -> Optional[sqlite3.Row]:
        rows = await self.fetch_all(sql, params)
        return rows[0] if rows else None

    async def execute(self, sql: str, params: Iterable = ()) -> int:
        assert self._conn is not None
        async with self._lock:
            cur = await self._conn.execute(sql, tuple(params))
            await self._conn.commit()
            last = cur.lastrowid or 0
            await cur.close()
            return int(last)

    # ---------- users ----------
    async def upsert_user(self, tg_id: int, username: str, first_name: str, *, is_admin_cfg: bool) -> sqlite3.Row:
        row = await self.fetch_one("SELECT * FROM users WHERE tg_id = ?", (tg_id,))
        if row is None:
            auto_ok = is_admin_cfg or not await self.get_bool("require_approval")
            status = "approved" if auto_ok else "pending"
            role = "admin" if is_admin_cfg else "user"
            await self.execute(
                "INSERT INTO users(tg_id, username, first_name, status, role, created_at, approved_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (tg_id, username or "", first_name or "", status, role, utc_now(),
                 utc_now() if status == "approved" else None),
            )
        else:
            await self.execute(
                "UPDATE users SET username = ?, first_name = ? WHERE tg_id = ?",
                (username or "", first_name or "", tg_id),
            )
            # env admins always stay admin, even if the row drifted
            if is_admin_cfg and (row["role"] != "admin" or row["status"] != "approved"):
                await self.execute(
                    "UPDATE users SET role='admin', status='approved' WHERE tg_id=?", (tg_id,)
                )
        return await self.fetch_one("SELECT * FROM users WHERE tg_id = ?", (tg_id,))  # type: ignore[return-value]

    async def get_user(self, tg_id: int) -> Optional[sqlite3.Row]:
        return await self.fetch_one("SELECT * FROM users WHERE tg_id = ?", (tg_id,))

    async def list_users(self, status: Optional[str] = None, limit: int = 20, offset: int = 0) -> list[sqlite3.Row]:
        if status:
            return await self.fetch_all(
                "SELECT * FROM users WHERE status = ? ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (status, limit, offset),
            )
        return await self.fetch_all(
            "SELECT * FROM users ORDER BY created_at DESC LIMIT ? OFFSET ?", (limit, offset)
        )

    async def set_user(self, tg_id: int, **fields: Any) -> None:
        if not fields:
            return
        allowed = {"status", "role", "daily_extracts", "daily_sends", "note", "approved_at"}
        sets, vals = [], []
        for key, val in fields.items():
            if key in allowed:
                sets.append(f"{key} = ?")
                vals.append(val)
        if not sets:
            return
        vals.append(tg_id)
        await self.execute(f"UPDATE users SET {', '.join(sets)} WHERE tg_id = ?", vals)

    async def count_users(self) -> dict[str, int]:
        rows = await self.fetch_all("SELECT status, COUNT(*) AS n FROM users GROUP BY status")
        out = {"pending": 0, "approved": 0, "banned": 0, "total": 0}
        for row in rows:
            out[row["status"]] = int(row["n"])
            out["total"] += int(row["n"])
        return out

    # ---------- usage ----------
    async def bump_usage(self, tg_id: int, field: str, amount: int = 1) -> None:
        assert field in {"extracts", "sends"}
        await self.execute(
            "INSERT INTO usage(tg_id, day, extracts, sends) VALUES(?,?,?,?)"
            " ON CONFLICT(tg_id, day) DO UPDATE SET"
            f" {field} = {field} + excluded.{field}",
            (tg_id, today(), amount if field == "extracts" else 0,
             amount if field == "sends" else 0),
        )

    async def get_usage(self, tg_id: int) -> tuple[int, int]:
        row = await self.fetch_one(
            "SELECT extracts, sends FROM usage WHERE tg_id = ? AND day = ?", (tg_id, today())
        )
        return (int(row["extracts"]), int(row["sends"])) if row else (0, 0)

    async def reset_usage(self, tg_id: int) -> None:
        await self.execute("DELETE FROM usage WHERE tg_id = ? AND day = ?", (tg_id, today()))

    # ---------- creds ----------
    async def save_creds(self, tg_id: int, adapter_id: str, payload_enc: str) -> None:
        await self.execute(
            "INSERT INTO creds(tg_id, adapter_id, payload, created_at) VALUES(?,?,?,?)"
            " ON CONFLICT(tg_id, adapter_id) DO UPDATE SET payload = excluded.payload,"
            " created_at = excluded.created_at",
            (tg_id, adapter_id, payload_enc, utc_now()),
        )

    async def get_creds(self, tg_id: int, adapter_id: str) -> Optional[str]:
        row = await self.fetch_one(
            "SELECT payload FROM creds WHERE tg_id = ? AND adapter_id = ?", (tg_id, adapter_id)
        )
        return row["payload"] if row else None

    async def list_creds(self, tg_id: int) -> list[sqlite3.Row]:
        return await self.fetch_all(
            "SELECT adapter_id, created_at FROM creds WHERE tg_id = ?", (tg_id,)
        )

    async def delete_creds(self, tg_id: int, adapter_id: Optional[str] = None) -> None:
        if adapter_id:
            await self.execute("DELETE FROM creds WHERE tg_id = ? AND adapter_id = ?", (tg_id, adapter_id))
        else:
            await self.execute("DELETE FROM creds WHERE tg_id = ?", (tg_id,))

    # ---------- jobs ----------
    async def create_job(self, tg_id: int, course_json: str) -> int:
        return await self.execute(
            "INSERT INTO jobs(tg_id, course, cursor, status, created_at) VALUES(?,?,0,'new',?)",
            (tg_id, course_json, utc_now()),
        )

    async def get_job(self, job_id: int) -> Optional[sqlite3.Row]:
        return await self.fetch_one("SELECT * FROM jobs WHERE id = ?", (job_id,))

    async def update_job(self, job_id: int, **fields: Any) -> None:
        sets, vals = [], []
        for key, val in fields.items():
            if key in {"cursor", "status", "course"}:
                sets.append(f"{key} = ?")
                vals.append(val)
        if not sets:
            return
        vals.append(job_id)
        await self.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id = ?", vals)

    async def last_job(self, tg_id: int) -> Optional[sqlite3.Row]:
        return await self.fetch_one(
            "SELECT * FROM jobs WHERE tg_id = ? AND status != 'done' ORDER BY id DESC LIMIT 1",
            (tg_id,),
        )

    # ---------- settings ----------
    async def get_setting(self, key: str, default: str = "") -> str:
        row = await self.fetch_one("SELECT value FROM settings WHERE key = ?", (key,))
        return row["value"] if row else default

    async def get_bool(self, key: str) -> bool:
        return (await self.get_setting(key, DEFAULT_SETTINGS.get(key, "false"))).lower() in {
            "1", "true", "yes", "on"
        }

    async def get_int(self, key: str) -> int:
        raw = await self.get_setting(key, DEFAULT_SETTINGS.get(key, "0"))
        try:
            return int(raw)
        except ValueError:
            return 0

    async def set_setting(self, key: str, value: str) -> None:
        await self.execute(
            "INSERT INTO settings(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )

    async def all_settings(self) -> dict[str, str]:
        rows = await self.fetch_all("SELECT key, value FROM settings ORDER BY key")
        return {r["key"]: r["value"] for r in rows}

    # ---------- events ----------
    async def log_event(self, tg_id: Optional[int], kind: str, detail: str = "") -> None:
        try:
            await self.execute(
                "INSERT INTO events(tg_id, kind, detail, at) VALUES(?,?,?,?)",
                (tg_id, kind, detail[:900], utc_now()),
            )
        except Exception:  # logging must never break a flow
            pass

    async def recent_events(self, limit: int = 15) -> list[sqlite3.Row]:
        return await self.fetch_all("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))

    async def user_events(self, tg_id: int, limit: int = 10) -> list[sqlite3.Row]:
        return await self.fetch_all(
            "SELECT * FROM events WHERE tg_id = ? ORDER BY id DESC LIMIT ?", (tg_id, limit)
        )


def dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)
