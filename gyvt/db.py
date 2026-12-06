"""Stan aplikacji w SQLite (data/gyvt.sqlite3). Przetrwa restart i aktualizacje.

Zmiany schematu dodajemy jako kolejne wpisy w MIGRATIONS – stara baza
zostanie automatycznie podniesiona do nowej wersji przy starcie.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

MIGRATIONS: list[str] = [
    # v1
    """
    CREATE TABLE roots (
        id INTEGER PRIMARY KEY,
        path TEXT NOT NULL UNIQUE,
        last_scan_at REAL
    );
    CREATE TABLE files (
        id INTEGER PRIMARY KEY,
        root_id INTEGER NOT NULL REFERENCES roots(id) ON DELETE CASCADE,
        path TEXT NOT NULL UNIQUE,
        rel_path TEXT NOT NULL,
        size INTEGER NOT NULL,
        mtime REAL NOT NULL,
        scanned_at REAL,
        probe_ok INTEGER NOT NULL DEFAULT 0,
        probe_error TEXT,
        info_json TEXT,
        probe_json TEXT,
        container TEXT,
        vcodec TEXT,
        width INTEGER,
        height INTEGER,
        fps REAL,
        duration REAL,
        video_bitrate REAL,
        total_bitrate REAL,
        bit_depth INTEGER,
        hdr INTEGER,
        vfr INTEGER,
        audio_tracks INTEGER,
        subtitle_tracks INTEGER,
        bpp REAL,
        est_size INTEGER,
        est_saving REAL,
        recommendation TEXT,
        reason TEXT,
        notes_json TEXT,
        selected INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'scanned'
    );
    CREATE INDEX files_root ON files(root_id);
    """,
]

LIST_COLUMNS = (
    "id, root_id, path, rel_path, size, mtime, scanned_at, probe_ok, probe_error, info_json, "
    "container, vcodec, width, height, fps, duration, video_bitrate, total_bitrate, bit_depth, "
    "hdr, vfr, audio_tracks, subtitle_tracks, bpp, est_size, est_saving, recommendation, reason, "
    "notes_json, selected, status"
)


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._migrate()

    def _migrate(self) -> None:
        with self._lock:
            current = self._conn.execute("PRAGMA user_version").fetchone()[0]
            for version, script in enumerate(MIGRATIONS, start=1):
                if version > current:
                    self._conn.executescript(script)
                    self._conn.execute(f"PRAGMA user_version = {version}")
            self._conn.commit()

    # ----------------------------------------------------------------- roots
    def upsert_root(self, path: str) -> int:
        with self._lock:
            self._conn.execute("INSERT OR IGNORE INTO roots(path) VALUES (?)", (path,))
            self._conn.commit()
            return self._conn.execute("SELECT id FROM roots WHERE path=?", (path,)).fetchone()[0]

    def touch_root(self, root_id: int) -> None:
        with self._lock:
            self._conn.execute("UPDATE roots SET last_scan_at=? WHERE id=?", (time.time(), root_id))
            self._conn.commit()

    def list_roots(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT r.id, r.path, r.last_scan_at, COUNT(f.id) AS files,
                          COALESCE(SUM(f.size), 0) AS size
                   FROM roots r LEFT JOIN files f ON f.root_id = r.id
                   GROUP BY r.id ORDER BY r.last_scan_at DESC NULLS LAST"""
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_root(self, root_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM files WHERE root_id=?", (root_id,))
            self._conn.execute("DELETE FROM roots WHERE id=?", (root_id,))
            self._conn.commit()

    # ----------------------------------------------------------------- files
    def known_files(self, root_id: int) -> dict[str, tuple[int, float, int]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT path, size, mtime, probe_ok FROM files WHERE root_id=?", (root_id,)
            ).fetchall()
        return {r["path"]: (r["size"], r["mtime"], r["probe_ok"]) for r in rows}

    def remove_missing(self, root_id: int, present: Iterable[str]) -> int:
        present = set(present)
        with self._lock:
            rows = self._conn.execute("SELECT id, path FROM files WHERE root_id=?", (root_id,)).fetchall()
            gone = [r["id"] for r in rows if r["path"] not in present]
            self._conn.executemany("DELETE FROM files WHERE id=?", [(i,) for i in gone])
            self._conn.commit()
        return len(gone)

    def save_file(self, row: dict[str, Any]) -> None:
        cols = list(row.keys())
        placeholders = ", ".join("?" for _ in cols)
        # Przy ponownym skanie zachowujemy wybór użytkownika i status w pipeline.
        updates = ", ".join(f"{c}=excluded.{c}" for c in cols if c not in ("path", "selected"))
        sql = (f"INSERT INTO files({', '.join(cols)}) VALUES ({placeholders}) "
               f"ON CONFLICT(path) DO UPDATE SET {updates}")
        with self._lock:
            self._conn.execute(sql, [row[c] for c in cols])
            self._conn.commit()

    def list_files(self, root_id: int | None = None) -> list[dict]:
        sql = f"SELECT {LIST_COLUMNS} FROM files"
        args: tuple = ()
        if root_id is not None:
            sql += " WHERE root_id=?"
            args = (root_id,)
        sql += " ORDER BY rel_path"
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["info"] = json.loads(d.pop("info_json") or "null")
            d["notes"] = json.loads(d.pop("notes_json") or "[]")
            d["hdr"] = bool(d["hdr"])
            d["vfr"] = bool(d["vfr"])
            d["selected"] = bool(d["selected"])
            d["probe_ok"] = bool(d["probe_ok"])
            out.append(d)
        return out

    def get_probe(self, file_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT probe_json FROM files WHERE id=?", (file_id,)).fetchone()
        return json.loads(row["probe_json"]) if row and row["probe_json"] else None

    def infos_for_root(self, root_id: int) -> list[tuple[int, int, dict]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, size, info_json FROM files WHERE root_id=? AND probe_ok=1", (root_id,)
            ).fetchall()
        return [(r["id"], r["size"], json.loads(r["info_json"])) for r in rows if r["info_json"]]

    def update_analysis(self, updates: list[tuple[int, dict]]) -> None:
        with self._lock:
            for file_id, res in updates:
                self._conn.execute(
                    """UPDATE files SET bpp=?, est_size=?, est_saving=?, recommendation=?,
                       reason=?, notes_json=? WHERE id=?""",
                    (res.get("bpp"), res.get("est_size"), res.get("est_saving"),
                     res["recommendation"], res["reason"], json.dumps(res.get("notes", [])), file_id),
                )
            self._conn.commit()

    def set_selected(self, ids: list[int], selected: bool) -> None:
        with self._lock:
            self._conn.executemany("UPDATE files SET selected=? WHERE id=?",
                                   [(int(selected), i) for i in ids])
            self._conn.commit()
