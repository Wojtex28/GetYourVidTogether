"""Serwer HTTP: API dla interfejsu + pliki statyczne (gyvt/static)."""

from __future__ import annotations

import csv
import io
import os
import subprocess
import sys
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .config import DATA_DIR, load_config
from .db import Database
from .diagnostics import Diagnostics
from .encode_queue import EncodeQueue
from .encoding import STAGING_DIR_NAME
from .scanner import Scanner

STATIC_DIR = Path(__file__).resolve().parent / "static"
SAMPLES_DIR = DATA_DIR / "samples"

cfg = load_config()
db = Database(DATA_DIR / "gyvt.sqlite3")
scanner = Scanner(db, cfg)
diagnostics = Diagnostics(cfg, DATA_DIR / "diagnostics.json")
encode_queue = EncodeQueue(db, cfg, diagnostics, SAMPLES_DIR)

app = FastAPI(title="GetYourVidTogether", version=__version__)


# ------------------------------------------------------------------ models
class ScanRequest(BaseModel):
    path: str
    force: bool = False


class SelectRequest(BaseModel):
    ids: list[int]
    selected: bool


class QueueAddRequest(BaseModel):
    file_ids: list[int]
    kind: str = "encode"
    force: bool = False


class SettingsRequest(BaseModel):
    encoder: str | None = None
    quality: str | None = None
    low_priority: bool | None = None


# ------------------------------------------------------------------ general
@app.get("/api/info")
def info():
    return {"version": __version__, "checks": diagnostics.quick(), "config": cfg.get("_paths"),
            "analysis": cfg["analysis"]}


_PICKER_SCRIPT = r"""
import os, sys, tkinter as tk
from tkinter import filedialog
root = tk.Tk(); root.withdraw(); root.attributes('-topmost', True)
p = filedialog.askdirectory(title='Wybierz folder z nagraniami', initialdir=sys.argv[1] or None, mustexist=True)
sys.stdout.write(os.path.normpath(p) if p else '')
"""


@app.post("/api/pick-folder")
def pick_folder(initial: str = ""):
    """Otwiera systemowe okno wyboru folderu (działa, bo serwer chodzi na Twoim komputerze)."""
    try:
        res = subprocess.run(
            [sys.executable, "-c", _PICKER_SCRIPT, initial if os.path.isdir(initial) else ""],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(500, f"Nie udało się otworzyć okna wyboru: {exc}")
    if res.returncode != 0:
        raise HTTPException(500, "Okno wyboru folderu jest niedostępne – wklej ścieżkę ręcznie.")
    return {"path": res.stdout.strip() or None}


def _inside(path: str, base: str) -> bool:
    p, b = os.path.normcase(os.path.normpath(path)), os.path.normcase(os.path.normpath(base))
    try:
        return os.path.commonpath([p, b]) == b
    except ValueError:  # różne dyski na Windows
        return False


def _allowed_path(path: str) -> bool:
    """Otwierać pozwalamy tylko to, co aplikacja zna: próbki i zawartość zeskanowanych folderów
    (razem z ich _gyvt_staging) – nie dowolne ścieżki podesłane z zewnątrz."""
    if _inside(path, str(SAMPLES_DIR)):
        return True
    return any(_inside(path, r["path"]) for r in db.list_roots())


@app.post("/api/open-file")
def open_file(path: str):
    """Otwiera plik w domyślnym odtwarzaczu (np. próbkę do porównania jakości)."""
    if not _allowed_path(path) or not os.path.isfile(path):
        raise HTTPException(404, "Plik nie istnieje")
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])
    return {"ok": True}


@app.post("/api/open-folder")
def open_folder(path: str):
    """Otwiera folder (lub zaznacza plik) w Eksploratorze."""
    if not _allowed_path(path) or not os.path.exists(path):
        raise HTTPException(404, "Ścieżka nie istnieje")
    if sys.platform == "win32":
        if os.path.isfile(path):
            subprocess.Popen(["explorer", "/select,", path])
        else:
            os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path] if os.path.isfile(path) else ["open", path])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path) if os.path.isfile(path) else path])
    return {"ok": True}


# ------------------------------------------------------------------ roots & files
@app.get("/api/roots")
def roots():
    out = []
    for r in db.list_roots():
        staging = os.path.join(r["path"], STAGING_DIR_NAME)
        out.append({**r, "staging": staging, "staging_exists": os.path.isdir(staging)})
    return out


@app.delete("/api/roots/{root_id}")
def forget_root(root_id: int):
    """Usuwa folder tylko z bazy aplikacji – pliki na dysku zostają nietknięte."""
    if scanner.status().get("running"):
        raise HTTPException(409, "Poczekaj na koniec skanu")
    db.delete_root(root_id)
    return {"ok": True}


@app.get("/api/files")
def files(root_id: int | None = None):
    return db.list_files(root_id)


@app.get("/api/files/{file_id}/probe")
def file_probe(file_id: int):
    data = db.get_probe(file_id)
    if data is None:
        raise HTTPException(404, "Brak danych ffprobe dla tego pliku")
    return data


@app.post("/api/files/select")
def select(req: SelectRequest):
    db.set_selected(req.ids, req.selected)
    return {"ok": True}


REC_LABELS = {"compress": "Kompresuj", "maybe": "Do rozważenia", "skip": "Nie warto", "error": "Błąd"}


@app.get("/api/files.csv")
def files_csv(root_id: int | None = None):
    buf = io.StringIO()
    buf.write("﻿")  # BOM, żeby Excel poprawnie pokazał polskie znaki
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Plik", "Rozmiar [GB]", "Kodek", "Rozdzielczość", "FPS", "Czas [min]",
                "Bitrate wideo [Mb/s]", "bpp", "Ścieżki audio", "HDR", "VFR",
                "Szac. rozmiar [GB]", "Szac. oszczędność [%]", "Rekomendacja", "Powód", "Zaznaczony"])
    for f in db.list_files(root_id):
        def n(v, d=2):
            return f"{v:.{d}f}".replace(".", ",") if isinstance(v, (int, float)) else ""
        w.writerow([
            f["rel_path"], n(f["size"] / 1e9), f["vcodec"] or "",
            f"{f['width']}x{f['height']}" if f["width"] else "", n(f["fps"], 2),
            n((f["duration"] or 0) / 60, 1) if f["duration"] else "",
            n((f["video_bitrate"] or 0) / 1e6, 1) if f["video_bitrate"] else "", n(f["bpp"], 3),
            f["audio_tracks"] if f["audio_tracks"] is not None else "",
            "tak" if f["hdr"] else "", "tak" if f["vfr"] else "",
            n(f["est_size"] / 1e9) if f["est_size"] else "",
            n(f["est_saving"] * 100, 0) if f["est_saving"] is not None else "",
            REC_LABELS.get(f["recommendation"] or "", ""), f["reason"] or "",
            "tak" if f["selected"] else "",
        ])
    buf.seek(0)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": 'attachment; filename="raport_nagran.csv"'})


# ------------------------------------------------------------------ scan
@app.post("/api/scan")
def scan(req: ScanRequest):
    try:
        return scanner.start(req.path, req.force)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))


@app.get("/api/scan/status")
def scan_status():
    return scanner.status()


@app.post("/api/scan/cancel")
def scan_cancel():
    scanner.cancel()
    return {"ok": True}


# ------------------------------------------------------------------ queue
@app.get("/api/queue")
def queue_status():
    return {**encode_queue.status(), "jobs": db.list_jobs()}


@app.post("/api/queue/add")
def queue_add(req: QueueAddRequest):
    if req.kind not in ("encode", "sample"):
        raise HTTPException(400, "Nieznany rodzaj zadania")
    res = db.add_jobs(req.file_ids, req.kind, req.force)
    encode_queue.notify_added()
    return res


@app.post("/api/queue/start")
def queue_start():
    encode_queue.start()
    return encode_queue.status()


@app.post("/api/queue/pause")
def queue_pause():
    encode_queue.pause()
    return encode_queue.status()


@app.post("/api/queue/stop-current")
def queue_stop_current():
    encode_queue.stop_current()
    return encode_queue.status()


@app.post("/api/queue/clear")
def queue_clear():
    return {"removed": db.clear_finished()}


@app.delete("/api/queue/jobs/{job_id}")
def queue_remove(job_id: int):
    encode_queue.remove_job(job_id)
    return {"ok": True}


@app.post("/api/queue/jobs/{job_id}/retry")
def queue_retry(job_id: int):
    encode_queue.retry_job(job_id)
    return {"ok": True}


@app.get("/api/settings")
def get_settings():
    return encode_queue.settings()


@app.put("/api/settings")
def put_settings(req: SettingsRequest):
    try:
        return encode_queue.update_settings(req.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/samples/{file_id}")
def sample_files(file_id: int):
    enc = SAMPLES_DIR / f"sample_{file_id}.mkv"
    orig = SAMPLES_DIR / f"sample_{file_id}_oryginal.mkv"
    return {"encoded": str(enc) if enc.exists() else None, "original": str(orig) if orig.exists() else None}


# ------------------------------------------------------------------ diagnostics
@app.get("/api/diagnostics")
def diag_status():
    return diagnostics.status()


@app.post("/api/diagnostics/run")
def diag_run():
    diagnostics.start()
    return diagnostics.status()


# ------------------------------------------------------------------ static UI
@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
