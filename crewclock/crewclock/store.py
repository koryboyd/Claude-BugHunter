from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path

from .state import SINGLETON_KINDS, Event

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    camera TEXT NOT NULL,
    kind TEXT NOT NULL,
    ts TEXT NOT NULL,
    epoch REAL NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}',
    snapshot TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_day ON events(day, camera, epoch);
CREATE UNIQUE INDEX IF NOT EXISTS idx_events_singleton
    ON events(day, camera, kind) WHERE kind IN ('ARRIVAL', 'WORK_START');
CREATE TABLE IF NOT EXISTS samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    camera TEXT NOT NULL,
    ts TEXT NOT NULL,
    epoch REAL NOT NULL,
    kind TEXT NOT NULL,
    work INTEGER NOT NULL DEFAULT 0,
    muster INTEGER NOT NULL DEFAULT 0,
    rest INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    motion REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_samples_day ON samples(day, camera, epoch);
CREATE TABLE IF NOT EXISTS health (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    camera TEXT NOT NULL,
    ts TEXT NOT NULL,
    epoch REAL NOT NULL,
    status TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_health_day ON health(day, camera, epoch);
"""

PRESENCE = "presence"
HEARTBEAT = "heartbeat"


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', '1')"
        )
        self.conn.commit()

    def close(self) -> None:
        try:
            self.conn.commit()
        finally:
            self.conn.close()

    def add_event(self, day: dt.date, event: Event, snapshot: str | None = None) -> bool:
        sql = "INSERT {} INTO events(day, camera, kind, ts, epoch, meta, snapshot) VALUES(?,?,?,?,?,?,?)"
        sql = sql.format("OR IGNORE" if event.kind in SINGLETON_KINDS else "")
        cur = self.conn.execute(
            sql,
            (
                day.isoformat(),
                event.camera,
                event.kind,
                event.ts.isoformat(),
                event.ts.timestamp(),
                json.dumps(event.meta, default=str),
                snapshot,
            ),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def add_sample(
        self,
        day: dt.date,
        camera: str,
        ts: dt.datetime,
        kind: str,
        work: int,
        muster: int,
        rest: int,
        total: int,
        motion: float,
    ) -> None:
        self.conn.execute(
            "INSERT INTO samples(day, camera, ts, epoch, kind, work, muster, rest, total, motion)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                day.isoformat(),
                camera,
                ts.isoformat(),
                ts.timestamp(),
                kind,
                work,
                muster,
                rest,
                total,
                float(motion),
            ),
        )

    def add_health(
        self, day: dt.date, camera: str, ts: dt.datetime, status: str, detail: str = ""
    ) -> None:
        self.conn.execute(
            "INSERT INTO health(day, camera, ts, epoch, status, detail) VALUES(?,?,?,?,?,?)",
            (day.isoformat(), camera, ts.isoformat(), ts.timestamp(), status, detail),
        )
        self.conn.commit()

    def commit(self) -> None:
        self.conn.commit()

    def events(self, day: dt.date, camera: str | None = None) -> list[sqlite3.Row]:
        sql = "SELECT * FROM events WHERE day = ?"
        args: list[object] = [day.isoformat()]
        if camera:
            sql += " AND camera = ?"
            args.append(camera)
        sql += " ORDER BY epoch, id"
        return list(self.conn.execute(sql, args))

    def samples(
        self, day: dt.date, camera: str | None = None, presence_only: bool = False
    ) -> list[sqlite3.Row]:
        sql = "SELECT * FROM samples WHERE day = ?"
        args: list[object] = [day.isoformat()]
        if camera:
            sql += " AND camera = ?"
            args.append(camera)
        if presence_only:
            sql += " AND kind = ?"
            args.append(PRESENCE)
        sql += " ORDER BY epoch, id"
        return list(self.conn.execute(sql, args))

    def cameras_for_day(self, day: dt.date) -> list[str]:
        rows = self.conn.execute(
            "SELECT DISTINCT camera FROM ("
            " SELECT camera FROM samples WHERE day = ?"
            " UNION SELECT camera FROM events WHERE day = ?) ORDER BY camera",
            (day.isoformat(), day.isoformat()),
        )
        return [r[0] for r in rows]

    def days(self, limit: int = 400) -> list[dt.date]:
        rows = self.conn.execute(
            "SELECT DISTINCT day FROM samples ORDER BY day DESC LIMIT ?", (limit,)
        )
        return [dt.date.fromisoformat(r[0]) for r in rows]

    def health(self, day: dt.date, camera: str | None = None) -> list[sqlite3.Row]:
        sql = "SELECT * FROM health WHERE day = ?"
        args: list[object] = [day.isoformat()]
        if camera:
            sql += " AND camera = ?"
            args.append(camera)
        sql += " ORDER BY epoch, id"
        return list(self.conn.execute(sql, args))

    def prune(self, before: dt.date) -> dict[str, int]:
        counts: dict[str, int] = {}
        for table in ("samples", "events", "health"):
            cur = self.conn.execute(f"DELETE FROM {table} WHERE day < ?", (before.isoformat(),))
            counts[table] = cur.rowcount
        self.conn.commit()
        self.conn.execute("VACUUM")
        return counts
