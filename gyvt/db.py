"""Stan aplikacji w SQLite (data/gyvt.sqlite3). Przetrwa restart i aktualizacje.

Zmiany schematu dodajemy jako kolejne wpisy w MIGRATIONS – stara baza
zostanie automatycznie podniesiona do nowej wersji przy starcie.
"""

from __future__ import annotations

import json
import os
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
    # v2 – kolejka kodowania, ustawienia, wyniki próbek
    """
    CREATE TABLE settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    CREATE TABLE jobs (
        id INTEGER PRIMARY KEY,
        file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        status TEXT NOT NULL,
        position REAL NOT NULL,
        created_at REAL NOT NULL,
        started_at REAL,
        finished_at REAL,
        encoder TEXT,
        quality TEXT,
        command TEXT,
        output_path TEXT,
        progress REAL,
        fps REAL,
        speed REAL,
        out_size INTEGER,
        media_duration REAL,
        error TEXT,
        notes_json TEXT
    );
    CREATE INDEX jobs_file ON jobs(file_id);
    CREATE INDEX jobs_status ON jobs(status);
    ALTER TABLE files ADD COLUMN sample_est_size INTEGER;
    ALTER TABLE files ADD COLUMN sample_fps REAL;
    ALTER TABLE files ADD COLUMN sample_at REAL;
    ALTER TABLE files ADD COLUMN sample_encoder TEXT;
    ALTER TABLE files ADD COLUMN sample_quality TEXT;
    """,
    # v3 – folder docelowy, format pliku, weryfikacja
    """
    ALTER TABLE roots ADD COLUMN output_dir TEXT;
    ALTER TABLE jobs ADD COLUMN container TEXT;
    ALTER TABLE jobs ADD COLUMN verify_status TEXT;
    ALTER TABLE jobs ADD COLUMN verify_error TEXT;
    ALTER TABLE jobs ADD COLUMN verified_at REAL;
    ALTER TABLE jobs ADD COLUMN target_job_id INTEGER;
    CREATE INDEX jobs_kind_status ON jobs(kind, status, position);
    """,
    # v4 – kompletowanie archiwum: kopie oryginałów i przenoszenie wyników z v0.2
    """
    ALTER TABLE jobs ADD COLUMN source_path TEXT;
    CREATE INDEX jobs_file_kind ON jobs(file_id, kind);
    """,
    # v5 – zakończone udziały (archiwum gotowe, oryginały można usunąć)
    """
    ALTER TABLE roots ADD COLUMN closed_at REAL;
    ALTER TABLE roots ADD COLUMN closed_json TEXT;
    """,
    # v6 – końcówka logu ffmpeg przy nieudanym zadaniu (żeby było widać prawdziwą przyczynę)
    """
    ALTER TABLE jobs ADD COLUMN log_tail TEXT;
    """,
]

JOB_ACTIVE = ("queued", "running")

LIST_COLUMNS = (
    "f.id, f.root_id, f.path, f.rel_path, f.size, f.mtime, f.scanned_at, f.probe_ok, f.probe_error, "
    "f.info_json, f.container, f.vcodec, f.width, f.height, f.fps, f.duration, f.video_bitrate, "
    "f.total_bitrate, f.bit_depth, f.hdr, f.vfr, f.audio_tracks, f.subtitle_tracks, f.bpp, f.est_size, "
    "f.est_saving, f.recommendation, f.reason, f.notes_json, f.selected, "
    "f.sample_est_size, f.sample_fps, f.sample_at, f.sample_encoder, f.sample_quality, "
    "j.id AS job_id, j.status AS job_status, j.output_path AS job_output, j.out_size AS job_out_size, "
    "j.error AS job_error, j.verify_status, j.verify_error, j.container AS job_container, "
    "j.notes_json AS job_notes_json, j.encoder AS job_encoder, "
    "s.status AS sample_status, "
    "c.kind AS archive_kind, c.status AS archive_status, c.output_path AS archive_output, c.error AS archive_error"
)
# Ostatnie zadanie kodowania i próbki dla każdego pliku.
# Wynik kompresji, który nic nie dał (≥ 90% oryginału) – patrz encode_queue.NO_GAIN_RATIO.
NO_GAIN_SQL = ("(j.status = 'done' AND j.verify_status = 'passed' AND COALESCE(f.size, 0) > 0 "
               "AND j.out_size >= 0.9 * f.size "
               "AND NOT (COALESCE(c.kind, '') = 'copy' AND COALESCE(c.status, '') IN ('queued','running')))")

LIST_JOINS = (
    " LEFT JOIN jobs j ON j.id = (SELECT MAX(id) FROM jobs WHERE file_id = f.id AND kind = 'encode')"
    " LEFT JOIN jobs s ON s.id = (SELECT MAX(id) FROM jobs WHERE file_id = f.id AND kind = 'sample')"
    " LEFT JOIN jobs c ON c.id = (SELECT MAX(id) FROM jobs WHERE file_id = f.id AND kind IN ('copy','move'))"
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
                """SELECT r.id, r.path, r.last_scan_at, r.output_dir, r.closed_at, r.closed_json, COUNT(f.id) AS files,
                          COALESCE(SUM(f.size), 0) AS size
                   FROM roots r LEFT JOIN files f ON f.root_id = r.id
                   GROUP BY r.id ORDER BY r.last_scan_at DESC NULLS LAST"""
            ).fetchall()
        return [dict(r) for r in rows]

    def set_root_output(self, root_id: int, output_dir: str | None) -> None:
        with self._lock:
            self._conn.execute("UPDATE roots SET output_dir=? WHERE id=?", (output_dir, root_id))
            self._conn.commit()

    def close_root(self, root_id: int, summary: dict) -> None:
        with self._lock:
            self._conn.execute("UPDATE roots SET closed_at=?, closed_json=? WHERE id=?",
                               (time.time(), json.dumps(summary, ensure_ascii=False), root_id))
            self._conn.commit()

    def was_closed(self, root_id: int) -> bool:
        """Udział był kiedyś zakończony (ma zapamiętaną listę z chwili zakończenia) – oryginały mogą nie istnieć."""
        with self._lock:
            row = self._conn.execute("SELECT closed_json FROM roots WHERE id=?", (root_id,)).fetchone()
        return bool(row and row[0])

    def reopen_root(self, root_id: int) -> None:
        with self._lock:
            # closed_json zostaje: to lista pozostałych plików z chwili zakończenia – po usunięciu oryginałów
            # jest jedynym źródłem tej wiedzy (ponowne sprawdzenie i zakończenie z niej korzystają)
            self._conn.execute("UPDATE roots SET closed_at=NULL WHERE id=?", (root_id,))
            self._conn.commit()

    def root_activity(self, root_id: int) -> dict:
        """Ostatnia aktywność zadań w udziale i liczba zadań w toku (do warunku zakończenia udziału)."""
        with self._lock:
            row = self._conn.execute(
                """SELECT MAX(COALESCE(j.finished_at, j.started_at, j.created_at)) AS last,
                          SUM(CASE WHEN j.status IN ('queued','running') THEN 1 ELSE 0 END) AS active
                   FROM jobs j JOIN files f ON f.id = j.file_id
                   WHERE f.root_id=? AND j.kind != 'sample'""", (root_id,)).fetchone()
        return {"last": row["last"], "active": int(row["active"] or 0)}

    def closed_file_ids(self, file_ids: list[int]) -> list[int]:
        if not file_ids:
            return []
        with self._lock:
            rows = self._conn.execute(
                f"""SELECT f.id FROM files f JOIN roots r ON r.id = f.root_id
                    WHERE r.closed_at IS NOT NULL AND f.id IN ({','.join('?' * len(file_ids))})""",
                file_ids).fetchall()
        return [r["id"] for r in rows]

    def get_root(self, root_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM roots WHERE id=?", (root_id,)).fetchone()
        return dict(row) if row else None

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

    def wrote_path(self, file_id: int, path: str, before_job: int) -> bool:
        """Czy wcześniejsze zadanie tego pliku (kopia/kodowanie) zapisało plik pod tą ścieżką – tzn. to „nasz” plik."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT output_path FROM jobs WHERE file_id=? AND id<? AND kind IN ('copy','encode','move') "
                "AND output_path IS NOT NULL", (file_id, before_job)).fetchall()
        norm = os.path.normcase(os.path.abspath(path))
        return any(os.path.normcase(os.path.abspath(r[0])) == norm for r in rows)

    def forget_missing_originals(self, root_id: int, keep: set[int] | None = None) -> list[str]:
        """Usuwa z listy (tylko z bazy!) nagrania udziału, których oryginału nie ma już na dysku –
        to samo, co robi ponowny skan, ale bez czytania całego udziału. Na dysku nic nie jest zmieniane."""
        with self._lock:
            rows = self._conn.execute("SELECT id, path, rel_path FROM files WHERE root_id=?", (root_id,)).fetchall()
        gone = [r for r in rows if r["id"] not in (keep or set()) and not os.path.exists(r["path"])]
        if gone:
            with self._lock:
                self._conn.executemany("DELETE FROM files WHERE id=?", [(r["id"],) for r in gone])
                self._conn.commit()
        return [r["rel_path"] for r in gone]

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

    def list_files(self, root_id: int | None = None, file_ids: list[int] | None = None) -> list[dict]:
        sql = f"SELECT {LIST_COLUMNS} FROM files f{LIST_JOINS}"
        args: tuple = ()
        if root_id is not None:
            sql += " WHERE f.root_id=?"
            args = (root_id,)
        elif file_ids is not None:
            sql += f" WHERE f.id IN ({','.join('?' * len(file_ids))})"
            args = tuple(file_ids)
        sql += " ORDER BY f.rel_path"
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
            d["status"] = d["job_status"] or "scanned"
            d["job_notes"] = json.loads(d.pop("job_notes_json") or "[]")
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

    def file_for_work(self, file_id: int) -> dict | None:
        """Wszystko, czego worker potrzebuje do zakodowania pliku."""
        with self._lock:
            row = self._conn.execute(
                """SELECT f.id, f.path, f.rel_path, f.size, f.mtime, f.duration, f.info_json, f.probe_json,
                          f.recommendation, r.path AS root, r.id AS root_id, r.output_dir
                   FROM files f JOIN roots r ON r.id = f.root_id WHERE f.id=?""", (file_id,)
            ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["info"] = json.loads(d.pop("info_json") or "null")
        d["probe"] = json.loads(d.pop("probe_json") or "null")
        return d

    def set_sample_result(self, file_id: int, est_size: int, fps: float | None,
                          encoder: str, quality: str) -> None:
        with self._lock:
            self._conn.execute(
                """UPDATE files SET sample_est_size=?, sample_fps=?, sample_at=?, sample_encoder=?,
                   sample_quality=? WHERE id=?""",
                (est_size, fps, time.time(), encoder, quality, file_id))
            self._conn.commit()

    # ----------------------------------------------------------------- settings
    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
        return {r["key"]: json.loads(r["value"]) for r in rows}

    def set_settings(self, values: dict[str, Any]) -> None:
        with self._lock:
            self._conn.executemany(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                [(k, json.dumps(v)) for k, v in values.items()])
            self._conn.commit()

    # ----------------------------------------------------------------- jobs
    def add_jobs(self, file_ids: list[int], kind: str, force: bool = False) -> dict[str, int]:
        """Dodaje zadania na koniec kolejki. Pomija pliki, które już czekają lub są w trakcie,
        a przy kodowaniu – także już zakodowane (chyba że force=True) i te z błędem odczytu."""
        added = skipped = 0
        now = time.time()
        with self._lock:
            pos = self._conn.execute("SELECT COALESCE(MAX(position), 0) FROM jobs").fetchone()[0]
            for fid in file_ids:
                ok = self._conn.execute("SELECT probe_ok FROM files WHERE id=?", (fid,)).fetchone()
                # Kopia bez zmian działa też dla plików, których ffprobe nie odczytał.
                if not ok or (not ok[0] and kind != "copy"):
                    skipped += 1
                    continue
                last = self._conn.execute(
                    "SELECT status, output_path FROM jobs WHERE file_id=? AND kind=? ORDER BY id DESC LIMIT 1",
                    (fid, kind)).fetchone()
                # kopia „gotowa”, ale pliku w archiwum już nie ma → można skopiować jeszcze raz
                gone = bool(last and kind == "copy" and last[0] == "done"
                            and not (last[1] and os.path.exists(last[1])))
                if last and (last[0] in JOB_ACTIVE or (last[0] == "done" and kind in ("encode", "copy", "move")
                                                      and not force and not gone)):
                    skipped += 1
                    continue
                if kind == "encode" and not force and self._conn.execute(
                        "SELECT 1 FROM jobs e WHERE e.id = (SELECT MAX(id) FROM jobs WHERE file_id=? AND kind='encode') "
                        "AND e.status='cancelled' AND (e.error LIKE 'Kompresja nic nie dała%' "
                        "OR e.error LIKE 'Obraz po kompresji nie zgadzał się%') AND EXISTS ("
                        "SELECT 1 FROM jobs c WHERE c.id = (SELECT MAX(id) FROM jobs WHERE file_id=? "
                        "AND kind IN ('copy','move')) AND c.status='done')", (fid, fid)).fetchone():
                    # „Bez zysku” – w archiwum jest już kopia oryginału; ponownie tylko przez „Koduj ponownie”
                    skipped += 1
                    continue
                target = None
                source = None
                if kind == "move":
                    # Przenosimy zweryfikowany wynik ostatniego kodowania (np. z _gyvt_staging z v0.2).
                    enc = self._conn.execute(
                        "SELECT id, output_path FROM jobs WHERE file_id=? AND kind='encode' AND status='done' "
                        "AND verify_status='passed' ORDER BY id DESC LIMIT 1", (fid,)).fetchone()
                    if not enc:
                        skipped += 1
                        continue
                    target, source = enc[0], enc[1]
                if kind == "verify":
                    # Weryfikujemy wynik ostatniego udanego kodowania tego pliku.
                    enc = self._conn.execute(
                        "SELECT id FROM jobs WHERE file_id=? AND kind='encode' AND status='done' "
                        "ORDER BY id DESC LIMIT 1", (fid,)).fetchone()
                    busy = self._conn.execute(
                        "SELECT 1 FROM jobs WHERE file_id=? AND kind='encode' AND status IN ('queued','running')",
                        (fid,)).fetchone()
                    if not enc or busy:
                        skipped += 1
                        continue
                    target = enc[0]
                pos += 1
                self._conn.execute(
                    "INSERT INTO jobs(file_id, kind, status, position, created_at, target_job_id, source_path) "
                    "VALUES (?,?,?,?,?,?,?)", (fid, kind, "queued", pos, now, target, source))
                added += 1
            self._conn.commit()
        return {"added": added, "skipped": skipped}

    def next_job(self, include_encodes: bool, root_id: int | None = None,
                 kinds: tuple[str, ...] = ("encode", "verify", "copy", "move"),
                 with_samples: bool = True) -> dict | None:
        """Próbki zawsze mają pierwszeństwo (są krótkie i działają też przy wstrzymanej kolejce).
        root_id = kolejka „tylko ten udział”: pozostałe zadania czekają.
        kinds/with_samples – stanowisko procesora bierze wyłącznie kodowania."""
        kind_sql = ",".join("?" * len(kinds))
        with self._lock:
            row = None
            if with_samples:
                row = self._conn.execute(
                    "SELECT * FROM jobs WHERE status='queued' AND kind='sample' ORDER BY position LIMIT 1"
                ).fetchone()
            if not row and include_encodes:
                if root_id is None:
                    row = self._conn.execute(
                        f"SELECT * FROM jobs q WHERE status='queued' AND kind IN ({kind_sql}) AND NOT EXISTS ("
                        "SELECT 1 FROM jobs r WHERE r.file_id = q.file_id AND r.kind = q.kind AND r.status = 'running') "
                        "ORDER BY position LIMIT 1", kinds).fetchone()
                else:
                    row = self._conn.execute(
                        f"SELECT j.* FROM jobs j JOIN files f ON f.id = j.file_id WHERE j.status='queued' "
                        f"AND j.kind IN ({kind_sql}) AND f.root_id=? AND NOT EXISTS ("
                        "SELECT 1 FROM jobs r WHERE r.file_id = j.file_id AND r.kind = j.kind AND r.status = 'running') "
                        "ORDER BY j.position LIMIT 1", (*kinds, root_id)).fetchone()
        return dict(row) if row else None

    def claim_next_job(self, include_encodes: bool, root_id: int | None = None,
                       kinds: tuple[str, ...] = ("encode", "verify", "copy", "move"),
                       with_samples: bool = True) -> dict | None:
        """Jak next_job, ale od razu oznacza zadanie jako 'running' – przy kilku równoległych
        stanowiskach dwa nie mogą wziąć tego samego pliku."""
        with self._lock:
            job = self.next_job(include_encodes, root_id, kinds, with_samples)
            if job is None:
                return None
            cur = self._conn.execute("UPDATE jobs SET status='running', started_at=? WHERE id=? AND status='queued'",
                                     (time.time(), job["id"]))
            self._conn.commit()
            if cur.rowcount != 1:
                return None
            job["status"] = "running"
            return job

    def update_job(self, job_id: int, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._conn.execute(f"UPDATE jobs SET {cols} WHERE id=?", [*fields.values(), job_id])
            self._conn.commit()

    def get_job(self, job_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return dict(row) if row else None

    def delete_job(self, job_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))
            self._conn.commit()

    def reset_interrupted(self) -> list[dict]:
        """Po restarcie: zadania 'running' wracają do kolejki (ich niedokończone pliki usuwamy)."""
        with self._lock:
            rows = self._conn.execute("SELECT * FROM jobs WHERE status='running'").fetchall()
            self._conn.execute(
                "UPDATE jobs SET status='queued', progress=NULL, fps=NULL, speed=NULL, started_at=NULL "
                "WHERE status='running'")
            self._conn.commit()
        return [dict(r) for r in rows]

    def list_jobs(self, limit_queued: int = 100, limit_finished: int = 100,
                  root_id: int | None = None) -> dict[str, Any]:
        """Bieżące + pierwsze N oczekujących + ostatnie N zakończonych. Przy tysiącach plików
        w kolejce nie ma sensu wysyłać (i rysować) wszystkiego co sekundę. root_id = tylko jeden udział."""
        base = ("SELECT j.*, f.rel_path, f.path AS source_path, f.size AS source_size, f.duration, "
                "f.est_size, f.sample_est_size, f.root_id, r.path AS root FROM jobs j "
                "JOIN files f ON f.id = j.file_id JOIN roots r ON r.id = f.root_id ")
        scope, args = ("AND f.root_id=? ", (root_id,)) if root_id is not None else ("", ())
        cnt = "SELECT COUNT(*) FROM jobs j JOIN files f ON f.id = j.file_id "
        with self._lock:
            running = self._conn.execute(base + "WHERE j.status='running' " + scope, args).fetchall()
            queued = self._conn.execute(
                base + "WHERE j.status='queued' " + scope + "ORDER BY j.kind='sample' DESC, j.position LIMIT ?",
                (*args, limit_queued)).fetchall()
            queued_total = self._conn.execute(cnt + "WHERE j.status='queued' " + scope, args).fetchone()[0]
            finished = self._conn.execute(
                base + "WHERE j.status NOT IN ('queued','running') " + scope + "ORDER BY j.finished_at DESC LIMIT ?",
                (*args, limit_finished)).fetchall()
            finished_total = self._conn.execute(
                cnt + "WHERE j.status NOT IN ('queued','running') " + scope, args).fetchone()[0]
            queued_all = self._conn.execute("SELECT COUNT(*) FROM jobs WHERE status='queued'").fetchone()[0]
        out = []
        for r in [*running, *queued, *finished]:
            d = dict(r)
            d["notes"] = json.loads(d.pop("notes_json") or "[]")
            d.pop("command", None)
            d["has_log"] = bool(d.pop("log_tail", None))
            out.append(d)
        return {"jobs": out, "queued_total": queued_total, "finished_total": finished_total,
                "queued_total_all": queued_all}

    def queue_stats(self, root_id: int | None = None) -> dict[str, Any]:
        scope, args = (" AND f.root_id=?", (root_id,)) if root_id is not None else ("", ())
        with self._lock:
            counts = {r[0]: r[1] for r in self._conn.execute(
                "SELECT j.status, COUNT(*) FROM jobs j JOIN files f ON f.id=j.file_id "
                "WHERE j.kind='encode'" + scope + " GROUP BY j.status", args).fetchall()}
            remaining = self._conn.execute(
                """SELECT COALESCE(SUM(f.duration), 0), COALESCE(SUM(f.size), 0) FROM jobs j
                   JOIN files f ON f.id=j.file_id WHERE j.kind='encode' AND j.status='queued'""" + scope,
                args).fetchone()
            # Średnia szybkość = sekundy nagrania / sekundy pracy, z ostatnich 20 udanych zadań (zawsze globalnie –
            # to cecha sprzętu, nie udziału).
            perf = self._conn.execute(
                """SELECT COALESCE(SUM(media_duration), 0), COALESCE(SUM(finished_at - started_at), 0)
                   FROM (SELECT media_duration, finished_at, started_at FROM jobs
                         WHERE kind='encode' AND status='done' AND media_duration > 0
                         ORDER BY finished_at DESC LIMIT 20)""").fetchone()
            verify = {r[0] or "none": r[1] for r in self._conn.execute(
                "SELECT j.verify_status, COUNT(*) FROM jobs j JOIN files f ON f.id=j.file_id "
                "WHERE j.kind='encode' AND j.status='done'" + scope + " GROUP BY j.verify_status", args).fetchall()}
            saved = self._conn.execute(
                """SELECT COALESCE(SUM(f.size), 0), COALESCE(SUM(j.out_size), 0) FROM jobs j
                   JOIN files f ON f.id=j.file_id WHERE j.kind='encode' AND j.status='done'
                   AND j.id = (SELECT MAX(id) FROM jobs WHERE file_id = j.file_id AND kind = 'encode')""" + scope,
                args).fetchone()
            # pozostałe zadania (kopie, przeniesienia, weryfikacje) – też trzeba móc je uruchomić
            other = self._conn.execute(
                "SELECT COUNT(*) FROM jobs j JOIN files f ON f.id=j.file_id "
                "WHERE j.kind IN ('copy','move','verify') AND j.status='queued'" + scope, args).fetchone()[0]
        return {
            "counts": counts,
            "queued_other": other,
            "cpu_no_gain": len(self.cpu_no_gain_ids(root_id)),
            "verified": verify.get("passed", 0),
            "unverified": verify.get("none", 0),
            "verify_failed": verify.get("failed", 0),
            "remaining_duration": remaining[0],
            "remaining_size": remaining[1],
            "avg_speed": perf[0] / perf[1] if perf[1] > 0 else None,
            "done_source_size": saved[0],
            "done_output_size": saved[1],
        }

    def cpu_no_gain_ids(self, root_id: int | None = None) -> list[int]:
        """Pliki „Bez zysku” z procesora sprzed v0.11.3 (za luźny limit bitrate'u SVT-AV1) – warto zakodować ponownie.
        Nowsze „Bez zysku” są prawdziwe, więc ich nie proponujemy."""
        before = self.get_settings().get("svt_cap_fixed_at")
        if not before:
            return []
        scope, args = (" AND f.root_id=?", (root_id,)) if root_id is not None else ("", ())
        with self._lock:
            rows = self._conn.execute(
                "SELECT f.id FROM jobs j JOIN files f ON f.id=j.file_id JOIN roots r ON r.id=f.root_id "
                "WHERE j.kind='encode' AND j.status='cancelled' AND j.encoder='libsvtav1' "
                "AND j.error LIKE 'Kompresja nic nie dała%' AND j.finished_at < ? AND r.closed_at IS NULL "
                "AND j.id = (SELECT MAX(id) FROM jobs WHERE file_id=j.file_id AND kind='encode') "
                "AND NOT EXISTS (SELECT 1 FROM jobs c WHERE c.file_id=f.id AND c.kind='copy' AND c.status='running')"
                + scope + " ORDER BY j.id", (before, *args)).fetchall()
        return [r[0] for r in rows]

    def cancel_queued_copies(self, file_ids: list[int]) -> None:
        with self._lock:
            self._conn.executemany(
                "UPDATE jobs SET status='cancelled', error='Plik będzie kodowany ponownie' "
                "WHERE file_id=? AND kind='copy' AND status='queued'", [(i,) for i in file_ids])
            self._conn.commit()

    def clear_finished(self) -> int:
        """Usuwa z listy zadania przerwane/z błędem, próbki i zakończone weryfikacje.
        Zakodowane zostają – to one mówią, który plik ma już wynik w folderze docelowym."""
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM jobs WHERE status IN ('failed','cancelled') "
                "OR (kind IN ('sample','verify') AND status='done')")
            # Zakończone kopie/przeniesienia zostają – mówią, co już jest w folderze docelowym.
            self._conn.commit()
            return cur.rowcount

    def unverified_file_ids(self, root_id: int | None = None) -> list[int]:
        """Pliki, których ostatnie udane kodowanie nie przeszło jeszcze weryfikacji (np. z v0.2)."""
        sql = ("SELECT j.file_id FROM jobs j JOIN files f ON f.id=j.file_id "
               "WHERE j.kind='encode' AND j.status='done' AND j.verify_status IS NULL "
               "AND j.id = (SELECT MAX(id) FROM jobs WHERE file_id=j.file_id AND kind='encode')")
        args: tuple = ()
        if root_id is not None:
            sql += " AND f.root_id=?"
            args = (root_id,)
        with self._lock:
            return [r[0] for r in self._conn.execute(sql, args).fetchall()]

    def output_dirs(self) -> list[str]:
        with self._lock:
            return [r[0] for r in self._conn.execute(
                "SELECT output_dir FROM roots WHERE output_dir IS NOT NULL").fetchall()]

    def latest_job(self, file_id: int, kinds: tuple[str, ...], status: str | None = None) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT * FROM jobs WHERE file_id=? AND kind IN ({','.join('?' * len(kinds))}) "
                + ("AND status=? " if status else "") + "ORDER BY id DESC LIMIT 1",
                (file_id, *kinds, *([status] if status else []))).fetchone()
        return dict(row) if row else None

    def no_gain_files(self, root_id: int) -> list[dict]:
        """Gotowe wyniki kompresji większe (albo prawie takie jak) oryginał – do zastąpienia kopią oryginału."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT f.id, f.rel_path, f.size, j.out_size FROM files f{LIST_JOINS} "
                f"WHERE f.root_id=? AND {NO_GAIN_SQL} ORDER BY f.rel_path", (root_id,)).fetchall()
        return [dict(r) for r in rows]

    def changed_since(self, root_id: int, since: float) -> list[int]:
        """Pliki udziału, których zadania (kodowanie/kopia/przeniesienie) zakończyły się albo trwają po `since`."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT DISTINCT j.file_id FROM jobs j JOIN files f ON f.id = j.file_id
                   WHERE f.root_id=? AND j.kind IN ('encode','copy','move','verify')
                   AND (j.status IN ('queued','running') OR COALESCE(j.finished_at, 0) > ?)""",
                (root_id, since)).fetchall()
        return [r[0] for r in rows]

    def job_log(self, job_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT j.id, j.kind, j.status, j.error, j.log_tail, j.command, f.rel_path FROM jobs j "
                "JOIN files f ON f.id = j.file_id WHERE j.id=?", (job_id,)).fetchone()
        return dict(row) if row else None

    def overview_stats(self) -> dict[str, Any]:
        """Podsumowanie wszystkich udziałów: oszczędność i czas pracy (zakładka Udziały)."""
        sql = f"""
            SELECT COUNT(*) AS files,
                   COALESCE(SUM(f.size), 0) AS size,
                   SUM(CASE WHEN j.status = 'done' AND j.verify_status = 'passed' THEN 1 ELSE 0 END) AS encoded,
                   SUM(CASE WHEN j.status = 'done' AND j.verify_status = 'passed' AND j.encoder = 'libsvtav1'
                            THEN 1 ELSE 0 END) AS encoded_cpu,
                   COALESCE(SUM(CASE WHEN j.status = 'done' AND j.verify_status = 'passed' THEN f.size ELSE 0 END), 0)
                       AS encoded_src,
                   COALESCE(SUM(CASE WHEN j.status = 'done' AND j.verify_status = 'passed' THEN j.out_size ELSE 0 END), 0)
                       AS encoded_out,
                   SUM(CASE WHEN NOT (COALESCE(j.status, '') = 'done' AND COALESCE(j.verify_status, '') = 'passed')
                             AND c.kind = 'copy' AND c.status = 'done' THEN 1 ELSE 0 END) AS copied,
                   COALESCE(SUM(CASE WHEN NOT (COALESCE(j.status, '') = 'done' AND COALESCE(j.verify_status, '') = 'passed')
                                      AND c.kind = 'copy' AND c.status = 'done' THEN f.size ELSE 0 END), 0) AS copied_size
            FROM files f{LIST_JOINS}"""
        with self._lock:
            row = dict(self._conn.execute(sql).fetchone())
            jobs = self._conn.execute(
                """SELECT started_at, finished_at, media_duration, fps FROM jobs
                   WHERE kind='encode' AND status='done' AND started_at IS NOT NULL AND finished_at > started_at
                   ORDER BY started_at""").fetchall()
        work = media = 0.0
        fps_sum = fps_n = 0.0
        wall = 0.0
        cur_start = cur_end = None
        for j in jobs:
            a, b = float(j["started_at"]), float(j["finished_at"])
            work += b - a
            media += float(j["media_duration"] or 0)
            if j["fps"]:
                fps_sum += float(j["fps"])
                fps_n += 1
            # czas „na zegarku”: nakładające się (równoległe) kodowania liczone raz
            if cur_end is None or a > cur_end:
                if cur_end is not None:
                    wall += cur_end - cur_start
                cur_start, cur_end = a, b
            else:
                cur_end = max(cur_end, b)
        if cur_end is not None:
            wall += cur_end - cur_start
        return {
            **{k: int(v or 0) for k, v in row.items()},
            "jobs": len(jobs),
            "work_seconds": work,       # suma czasu wszystkich kodowań (z weryfikacją)
            "wall_seconds": wall,       # realny czas, gdy coś się kodowało
            "media_seconds": media,     # ile godzin nagrań przeszło przez enkoder
            "avg_speed": media / work if work > 0 else None,
            "avg_fps": fps_sum / fps_n if fps_n else None,
            "first_at": float(jobs[0]["started_at"]) if jobs else None,
            "last_at": max(float(j["finished_at"]) for j in jobs) if jobs else None,
        }

    def share_stats(self) -> dict[int, dict[str, int]]:
        """Szybkie liczniki dla kart udziałów (bez dotykania dysku)."""
        no_gain = NO_GAIN_SQL
        # plik "bezczynny": nie ma kodowania ani kopii (gotowej, w kolejce, nieudanej)
        # (te same kategorie co archive.classify – karta i Archiwum docelowe muszą się zgadzać)
        idle = ("COALESCE(j.status, '') NOT IN ('done','queued','running','failed')"
                " AND COALESCE(c.status, '') NOT IN ('done','queued','running','failed')")
        copied = "(COALESCE(c.kind, '') = 'copy' AND COALESCE(c.status, '') = 'done')"
        sql = f"""
            SELECT f.root_id,
                   COUNT(*) AS files,
                   COALESCE(SUM(f.size), 0) AS size,
                   SUM(CASE WHEN (j.status = 'done' AND j.verify_status = 'passed')
                             OR (c.kind = 'copy' AND c.status = 'done') THEN 1 ELSE 0 END) AS ready,
                   SUM(CASE WHEN j.status IN ('queued','running') OR c.status IN ('queued','running')
                            THEN 1 ELSE 0 END) AS queued,
                   SUM(CASE WHEN (COALESCE(j.status, '') = 'failed' OR (COALESCE(j.status, '') = 'done' AND COALESCE(j.verify_status, '') = 'failed')
                                  OR (COALESCE(c.kind, '') = 'copy' AND COALESCE(c.status, '') = 'failed'))
                             AND NOT {copied}
                             AND NOT (COALESCE(j.status, '') = 'done' AND COALESCE(j.verify_status, '') = 'passed')
                             AND COALESCE(j.status, '') NOT IN ('queued','running')
                             AND COALESCE(c.status, '') NOT IN ('queued','running')
                            THEN 1 ELSE 0 END) AS problems,
                   SUM(CASE WHEN j.status = 'done' AND COALESCE(j.verify_status, '') NOT IN ('passed','failed')
                             AND NOT {copied} AND COALESCE(c.status, '') NOT IN ('queued','running')
                            THEN 1 ELSE 0 END) AS to_verify,
                   COALESCE(SUM(CASE WHEN j.status = 'done' AND j.verify_status = 'passed'
                                     THEN f.size - j.out_size ELSE 0 END), 0) AS saved,
                   SUM(CASE WHEN {idle} AND f.recommendation IN ('skip','error') THEN 1 ELSE 0 END) AS to_copy,
                   COALESCE(SUM(CASE WHEN {idle} AND f.recommendation IN ('skip','error')
                                     THEN f.size ELSE 0 END), 0) AS to_copy_size,
                   SUM(CASE WHEN {idle} AND COALESCE(f.recommendation, '') NOT IN ('skip','error')
                            THEN 1 ELSE 0 END) AS pending,
                   SUM(CASE WHEN {no_gain} THEN 1 ELSE 0 END) AS no_gain,
                   COALESCE(SUM(CASE WHEN {no_gain} THEN j.out_size - f.size ELSE 0 END), 0) AS no_gain_extra
            FROM files f{LIST_JOINS}
            GROUP BY f.root_id"""
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        return {r["root_id"]: dict(r) for r in rows}
