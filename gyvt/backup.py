"""Kopie zapasowe stanu aplikacji (baza z udziałami, wynikami skanów, kolejką i ustawieniami).

Kopie leżą w folderze `backups/` obok programu (poza gitem), jako skompresowane pliki
`gyvt-RRRR-MM-DD_GGMMSS-<powód>.sqlite3.gz`. Tworzone są:
- przy starcie aplikacji (jeśli ostatnia jest starsza niż godzina),
- co 6 godzin w trakcie działania,
- na żądanie (przycisk w Diagnostyce),
- automatycznie tuż przed przywróceniem innej kopii.

Przywracanie działa przy następnym starcie: wybrana kopia jest odkładana jako
`data/restore_pending.sqlite3.gz`, a start aplikacji podmienia bazę, zanim cokolwiek ją otworzy.
"""

from __future__ import annotations

import gzip
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import DATA_DIR, ROOT_DIR

log = logging.getLogger("gyvt.backup")

BACKUP_DIR = ROOT_DIR / "backups"
DB_PATH = DATA_DIR / "gyvt.sqlite3"
PENDING = DATA_DIR / "restore_pending.sqlite3.gz"
KEEP_AUTO = 10          # tyle najnowszych automatycznych kopii zostaje
INTERVAL = 6 * 3600     # kopia co 6 h działania
STARTUP_MIN_AGE = 3600  # przy starcie – tylko jeśli ostatnia kopia ma ponad godzinę

NAME_RE = re.compile(r"^gyvt-(\d{4}-\d{2}-\d{2}_\d{6})-([a-z]+)\.sqlite3\.gz$")
REASONS = {"start": "przy starcie", "auto": "automatyczna", "manual": "ręczna", "przedprzywroceniem": "przed przywróceniem"}

_lock = threading.Lock()


def list_backups() -> list[dict[str, Any]]:
    if not BACKUP_DIR.is_dir():
        return []
    out = []
    for p in BACKUP_DIR.iterdir():
        m = NAME_RE.match(p.name)
        if not m:
            continue
        created = datetime.strptime(m.group(1), "%Y-%m-%d_%H%M%S").timestamp()
        out.append({"name": p.name, "created": created, "size": p.stat().st_size,
                    "reason": m.group(2), "reason_label": REASONS.get(m.group(2), m.group(2))})
    return sorted(out, key=lambda b: b["created"], reverse=True)


def create_backup(reason: str = "manual") -> dict[str, Any] | None:
    """Spójna kopia (API kopii SQLite – bezpieczna także w trakcie pracy kolejki), skompresowana gzipem."""
    if not DB_PATH.exists():
        return None
    with _lock:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        target = BACKUP_DIR / f"gyvt-{stamp}-{reason}.sqlite3.gz"
        tmp = BACKUP_DIR / f".tmp-{stamp}.sqlite3"
        try:
            src = sqlite3.connect(str(DB_PATH))
            dst = sqlite3.connect(str(tmp))
            with dst:
                src.backup(dst)
            dst.close()
            src.close()
            with open(tmp, "rb") as fin, gzip.open(target, "wb", compresslevel=6) as fout:
                shutil.copyfileobj(fin, fout, 1024 * 1024)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        _rotate()
        log.info("Kopia zapasowa: %s", target.name)
        return next((b for b in list_backups() if b["name"] == target.name), None)


def _rotate() -> None:
    """Zostaw KEEP_AUTO najnowszych automatycznych; ręczne i "przed przywróceniem" zostają zawsze."""
    auto = [b for b in list_backups() if b["reason"] in ("start", "auto")]
    for b in auto[KEEP_AUTO:]:
        try:
            (BACKUP_DIR / b["name"]).unlink()
        except OSError:
            pass


def schedule_restore(name: str) -> None:
    if not NAME_RE.match(name) or not (BACKUP_DIR / name).is_file():
        raise ValueError("Nie ma takiej kopii")
    # sprawdź, czy to w ogóle poprawna baza, zanim cokolwiek podmienimy
    try:
        with gzip.open(BACKUP_DIR / name, "rb") as fh:
            if fh.read(16) != b"SQLite format 3\x00":
                raise ValueError("Plik kopii jest uszkodzony")
    except OSError:
        raise ValueError("Plik kopii jest uszkodzony")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(BACKUP_DIR / name, PENDING)


def cancel_restore() -> None:
    try:
        PENDING.unlink()
    except OSError:
        pass


def pending_restore() -> bool:
    return PENDING.exists()


def apply_pending_restore() -> str | None:
    """Wywoływane na starcie, ZANIM baza zostanie otwarta."""
    if not PENDING.exists():
        return None
    if DB_PATH.exists():
        create_backup("przedprzywroceniem")
    tmp = DATA_DIR / "restore_tmp.sqlite3"
    with gzip.open(PENDING, "rb") as fin, open(tmp, "wb") as fout:
        shutil.copyfileobj(fin, fout, 1024 * 1024)
    for suffix in ("", "-wal", "-shm"):  # pliki WAL starej bazy nie mogą zostać przy nowej
        try:
            Path(str(DB_PATH) + suffix).unlink()
        except OSError:
            pass
    os.replace(tmp, DB_PATH)
    PENDING.unlink()
    log.info("Przywrócono bazę z kopii zapasowej")
    return "Przywrócono stan aplikacji z kopii zapasowej."


def start_scheduler() -> None:
    def loop() -> None:
        latest = list_backups()
        if not latest or time.time() - latest[0]["created"] > STARTUP_MIN_AGE:
            try:
                create_backup("start")
            except Exception:
                log.exception("Kopia przy starcie nie powiodła się")
        while True:
            time.sleep(INTERVAL)
            try:
                create_backup("auto")
            except Exception:
                log.exception("Automatyczna kopia nie powiodła się")

    threading.Thread(target=loop, name="backup", daemon=True).start()
