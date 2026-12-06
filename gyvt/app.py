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
from .scanner import Scanner

STATIC_DIR = Path(__file__).resolve().parent / "static"

cfg = load_config()
db = Database(DATA_DIR / "gyvt.sqlite3")
scanner = Scanner(db, cfg)
diagnostics = Diagnostics(cfg, DATA_DIR / "diagnostics.json")

app = FastAPI(title="GetYourVidTogether", version=__version__)


# ------------------------------------------------------------------ models
class ScanRequest(BaseModel):
    path: str
    force: bool = False


class SelectRequest(BaseModel):
    ids: list[int]
    selected: bool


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


@app.post("/api/open-folder")
def open_folder(path: str):
    """Otwiera folder (lub zaznacza plik) w Eksploratorze."""
    if not os.path.exists(path):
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
    return db.list_roots()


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
