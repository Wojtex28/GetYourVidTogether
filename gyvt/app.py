"""Serwer HTTP: API dla interfejsu + pliki statyczne (gyvt/static)."""

from __future__ import annotations

import csv
import io
import logging
import os
import subprocess
import sys
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import threading

from . import __version__, analyzer, archive, backup, calibration, extras, validate
from .config import DATA_DIR, load_config
from .db import Database
from .diagnostics import Diagnostics
from .encode_queue import EncodeQueue
from .ffmpeg import find_binaries
from .filetimes import copy_times
from .encoding import STAGING_DIR_NAME, default_output_dir, is_inside, resolve_output_dir, same_file
from .scanner import Scanner

STATIC_DIR = Path(__file__).resolve().parent / "static"
SAMPLES_DIR = DATA_DIR / "samples"

cfg = load_config()
_restore_message = backup.apply_pending_restore()  # przed otwarciem bazy!
db = Database(DATA_DIR / "gyvt.sqlite3")
backup.start_scheduler()
scanner = Scanner(db, cfg)
diagnostics = Diagnostics(cfg, DATA_DIR / "diagnostics.json")
encode_queue = EncodeQueue(db, cfg, diagnostics, SAMPLES_DIR)
validator = validate.ShareValidator(db, lambda: find_binaries(cfg).ffprobe, cfg)
extras_copier = extras.ExtrasCopier()

_calib_lock = threading.Lock()
_calib_counter = {"n": 0}


def recalibrate() -> dict:
    """Przelicza kalibrację dla obecnego enkodera i jakości, potem szacunki wszystkich plików."""
    with _calib_lock:
        encoder = encode_queue.resolve_encoder()[0] or ""
        quality = encode_queue.settings()["quality"]
        calib = calibration.compute(calibration.rows_from_db(db, encoder, quality), encoder, quality)
        old = db.get_settings().get("calibration") or {}
        db.set_settings({"calibration": calib})
        if old.get("buckets") == calib["buckets"] and old.get("encoder") == encoder and old.get("quality") == quality:
            return calib  # nic się nie zmieniło w szacunkach
        changed: list[int] = []
        for r in db.list_roots():
            updates = [(fid, analyzer.analyze(info, size, cfg, calib)) for fid, size, info in db.infos_for_root(r["id"])]
            db.update_analysis(updates)
            changed += [fid for fid, _ in updates]
        encode_queue.mark_changed(*changed)
        return calib


def _after_encode() -> None:
    # Na początku przeliczaj po każdym pliku (szybko łapiemy kalibrację), potem co 5.
    _calib_counter["n"] += 1
    if _calib_counter["n"] <= 10 or _calib_counter["n"] % 5 == 0:
        threading.Thread(target=recalibrate, daemon=True).start()


encode_queue.on_encode_done = _after_encode


def _fix_existing_dates() -> None:
    """Jednorazowo (v0.5.3): wyniki zakodowane/skopiowane wcześniej dostają datę utworzenia
    (i modyfikacji) taką jak oryginał – wcześniej przenoszona była tylko data modyfikacji."""
    if db.get_settings().get("dates_fixed_v053"):
        return
    fixed = 0
    with db._lock:
        rows = db._conn.execute(
            """SELECT f.path, j.output_path FROM jobs j JOIN files f ON f.id = j.file_id
               WHERE j.status = 'done' AND j.kind IN ('encode', 'copy', 'move') AND j.output_path IS NOT NULL"""
        ).fetchall()
    for src, out in rows:
        try:
            if os.path.isfile(src) and os.path.isfile(out):
                copy_times(src, out)
                fixed += 1
        except OSError:
            continue
    db.set_settings({"dates_fixed_v053": True})
    logging.getLogger("gyvt").info("Poprawiono daty %d plików w archiwum", fixed)


threading.Thread(target=_fix_existing_dates, daemon=True).start()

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
    container: str | None = None
    verify_mode: str | None = None
    parallel: str | int | None = None
    after_queue: str | None = None
    name_suffix: str | None = None


class CompleteRequest(BaseModel):
    include_pending: bool = False  # pliki jeszcze nieskompresowane: skopiować oryginał zamiast czekać
    folder: str = ""  # podfolder udziału (np. "Nagrania z GDD AC130"), puste = cały udział
    expect_root: str | None = None  # ścieżka udziału widziana w oknie potwierdzenia – zabezpieczenie przed pomyłką
    include_extras: bool = False  # pozostałe pliki (nie-wideo) i foldery – kopiowane od razu w tle


class ValidateRequest(BaseModel):
    deep: bool = False  # dokładne: ffprobe każdego wyniku (długość, ścieżki) – wolniejsze


class FileIdsRequest(BaseModel):
    file_ids: list[int]


class OutputRequest(BaseModel):
    path: str | None = None  # puste = domyślny folder obok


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


def _allowed_path(path: str) -> bool:
    """Otwierać pozwalamy tylko to, co aplikacja zna: próbki, zeskanowane foldery i ich foldery
    docelowe – nie dowolne ścieżki podesłane z zewnątrz."""
    if is_inside(path, SAMPLES_DIR) or is_inside(path, backup.BACKUP_DIR):
        return True
    for r in db.list_roots():
        if is_inside(path, r["path"]) or is_inside(path, resolve_output_dir(r["path"], r.get("output_dir"))):
            return True
    return False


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
        output = resolve_output_dir(r["path"], r.get("output_dir"))
        legacy = os.path.join(r["path"], STAGING_DIR_NAME)
        out.append({**r, "output": output, "output_is_default": not r.get("output_dir"),
                    "output_exists": os.path.isdir(output),
                    "legacy_staging": legacy if os.path.isdir(legacy) else None})
    return out


@app.put("/api/roots/{root_id}/output")
def set_output(root_id: int, req: OutputRequest):
    """Ustawia folder docelowy dla zeskanowanego folderu. Nie może być nim sam folder z oryginałami."""
    root = db.get_root(root_id)
    if not root:
        raise HTTPException(404, "Nie ma takiego folderu")
    path = (req.path or "").strip().strip('"')
    if not path:
        db.set_root_output(root_id, None)
        return {"output": default_output_dir(root["path"])}
    path = os.path.normpath(path)
    if not os.path.isabs(path):
        raise HTTPException(400, "Podaj pełną ścieżkę, np. D:\\Archiwum")
    if same_file(path, root["path"]):
        raise HTTPException(400, "Folder docelowy nie może być folderem z oryginałami")
    if is_inside(root["path"], path):
        raise HTTPException(400, "Folder docelowy nie może zawierać folderu z oryginałami")
    db.set_root_output(root_id, path)
    return {"output": path}


@app.delete("/api/roots/{root_id}")
def forget_root(root_id: int):
    """Usuwa folder tylko z bazy aplikacji – pliki na dysku zostają nietknięte."""
    if scanner.status().get("running"):
        raise HTTPException(409, "Poczekaj na koniec skanu")
    db.delete_root(root_id)
    return {"ok": True}


@app.get("/api/files")
def files(root_id: int | None = None, ids: str | None = None):
    if ids is not None:
        id_list = [int(x) for x in ids.split(",") if x.strip().isdigit()]
        return db.list_files(file_ids=id_list) if id_list else []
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
def queue_status(since: float | None = None):
    out = {**encode_queue.status(), **db.list_jobs()}
    calib = db.get_settings().get("calibration") or {}
    out["calibration"] = {"encoder": calib.get("encoder"), "quality": calib.get("quality"),
                          "buckets": calib.get("buckets") or {}, "counts": calib.get("counts") or {},
                          "min_samples": calibration.MIN_SAMPLES}
    if since is not None:
        out["changed_files"] = encode_queue.changes_since(since)
    return out


@app.post("/api/queue/add")
def queue_add(req: QueueAddRequest):
    if req.kind not in ("encode", "sample", "verify"):
        raise HTTPException(400, "Nieznany rodzaj zadania")
    res = db.add_jobs(req.file_ids, req.kind, req.force)
    encode_queue.notify_added(req.file_ids)
    return res


@app.post("/api/queue/verify-unverified")
def queue_verify_unverified(root_id: int | None = None):
    """Dodaje weryfikację dla wszystkich plików zakodowanych bez niej (np. w v0.2)."""
    ids = db.unverified_file_ids(root_id)
    res = db.add_jobs(ids, "verify")
    encode_queue.notify_added(ids)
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


@app.post("/api/queue/retry-failed")
def queue_retry_failed():
    return {"retried": encode_queue.retry_failed()}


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
    values = req.model_dump(exclude_none=True)
    try:
        result = encode_queue.update_settings(values)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if "encoder" in values or "quality" in values:
        threading.Thread(target=recalibrate, daemon=True).start()  # szacunki dla nowych ustawień
    return result


@app.post("/api/power/cancel")
def power_cancel():
    encode_queue.cancel_power_action()
    return {"ok": True}


@app.get("/api/samples/{file_id}")
def sample_files(file_id: int):
    enc = next((p for p in SAMPLES_DIR.glob(f"sample_{file_id}.*") if ".gyvt-part" not in p.name), None)
    orig = SAMPLES_DIR / f"sample_{file_id}_oryginal.mkv"
    return {"encoded": str(enc) if enc else None, "original": str(orig) if orig.exists() else None}


# ------------------------------------------------------------------ archive
def _root_or_404(root_id: int) -> dict:
    root = db.get_root(root_id)
    if not root:
        raise HTTPException(404, "Nie ma takiego folderu")
    return root


def _scoped_files(root_id: int, folder: str) -> list[dict]:
    files = db.list_files(root_id)
    folder = folder.strip().strip("/\\").replace("\\", "/")
    if not folder:
        return files
    prefix = folder + "/"
    return [f for f in files if f["rel_path"].replace("\\", "/").startswith(prefix)]


@app.get("/api/shares")
def shares():
    """Udziały = zeskanowane foldery, każdy z własnym postępem i folderem docelowym."""
    stats = db.share_stats()
    out = []
    settings = db.get_settings()
    for r in db.list_roots():
        st = stats.get(r["id"], {})
        v = settings.get(f"validation:{r['id']}") or {}
        files = int(st.get("files") or 0)
        ready = int(st.get("ready") or 0)
        output = resolve_output_dir(r["path"], r.get("output_dir"))
        out.append({**r, "files": files, "size": int(st.get("size") or 0), "ready": ready,
                    "queued": int(st.get("queued") or 0), "problems": int(st.get("problems") or 0),
                    "saved": int(st.get("saved") or 0), "output": output,
                    "to_copy": int(st.get("to_copy") or 0), "pending": int(st.get("pending") or 0),
                    "to_copy_size": int(st.get("to_copy_size") or 0),
                    "validated_at": v.get("checked_at"), "validated_ok": v.get("ok_all"),
                    "validated_issues": (len(v.get("problems", [])) + len(v.get("dates", []))
                                         + len((v.get("other") or {}).get("missing", []))
                                         + len((v.get("other") or {}).get("missing_dirs", []))) if v else 0,
                    "output_exists": os.path.isdir(output), "complete": files > 0 and ready == files,
                    "available": os.path.isdir(r["path"])})
    return out


# ------------------------------------------------------------------ sprawdzenie udziału
@app.post("/api/shares/{root_id}/validate")
def share_validate(root_id: int, req: ValidateRequest):
    root = _root_or_404(root_id)
    if not os.path.isdir(root["path"]):
        raise HTTPException(400, "Folder udziału nie jest teraz dostępny")
    try:
        return validator.start(root, req.deep)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))


@app.get("/api/validate/status")
def validate_status():
    return validator.status()


@app.post("/api/validate/cancel")
def validate_cancel():
    validator.cancel()
    return {"ok": True}


@app.get("/api/shares/{root_id}/validation")
def share_validation(root_id: int):
    _root_or_404(root_id)
    return {"result": validator.last(root_id)}


@app.post("/api/shares/{root_id}/validation/relink")
def share_validation_relink(root_id: int, req: FileIdsRequest):
    """Przyjmuje nowe nazwy plików znalezionych w folderze docelowym (tylko zapis w bazie)."""
    root = _root_or_404(root_id)
    result = validator.last(root_id)
    if not result:
        raise HTTPException(400, "Najpierw sprawdź udział")
    n = validate.relink(db, root, result, req.file_ids)
    validator.save(root_id, result)
    encode_queue.mark_changed(*req.file_ids)
    return {"relinked": n, "result": result}


@app.post("/api/shares/{root_id}/validation/fix-dates")
def share_validation_fix_dates(root_id: int, req: FileIdsRequest):
    """Ustawia daty plików w archiwum jak w oryginałach."""
    root = _root_or_404(root_id)
    result = validator.last(root_id)
    if not result:
        raise HTTPException(400, "Najpierw sprawdź udział")
    n = validate.fix_dates(root, result, req.file_ids)
    validator.save(root_id, result)
    return {"fixed": n, "result": result}


@app.get("/api/archive/{root_id}")
def archive_plan(root_id: int, folder: str = ""):
    root = _root_or_404(root_id)
    result = archive.plan(root, _scoped_files(root_id, folder))
    result["folder"] = folder
    return result


@app.post("/api/archive/{root_id}/complete")
def archive_complete(root_id: int, req: CompleteRequest):
    """Dodaje do kolejki wszystko, czego brakuje do kompletnego archiwum."""
    root = _root_or_404(root_id)
    if req.expect_root is not None and not same_file(req.expect_root, root["path"]):
        raise HTTPException(409, "Udział zmienił się w międzyczasie – otwórz okno „Dokończ archiwum” jeszcze raz")
    p = archive.plan(root, _scoped_files(root_id, req.folder))
    by_state: dict[str, list[int]] = {}
    for fid, st in p["per_file"].items():
        by_state.setdefault(st, []).append(int(fid))
    copy_ids = by_state.get("to_copy", []) + (by_state.get("pending", []) if req.include_pending else [])
    res = {
        "copy": db.add_jobs(copy_ids, "copy")["added"] if copy_ids else 0,
        "move": db.add_jobs(by_state.get("to_move", []), "move")["added"] if by_state.get("to_move") else 0,
        "verify": db.add_jobs(by_state.get("needs_verify", []), "verify")["added"] if by_state.get("needs_verify") else 0,
    }
    encode_queue.notify_added(copy_ids + by_state.get("to_move", []) + by_state.get("needs_verify", []))
    res["extras"] = 0
    if req.include_extras:
        ep = extras.plan(root, db.list_files(root_id), cfg, db.list_roots())
        if ep["to_copy"] or ep["missing_dirs"]:
            try:
                extras_copier.start(root, ep)
            except RuntimeError as exc:
                raise HTTPException(409, str(exc))
            res["extras"] = len(ep["to_copy"])
            res["extras_dirs"] = len(ep["missing_dirs"])
    return res


@app.get("/api/archive/{root_id}/preview")
def archive_preview(root_id: int):
    """Co dokładnie zrobi „Dokończ archiwum” dla całego udziału – lista plików do okna potwierdzenia."""
    root = _root_or_404(root_id)
    files = db.list_files(root_id)
    out = archive.preview(root, files, encode_queue.settings().get("name_suffix") or "")
    out["extras"] = extras.public(extras.plan(root, files, cfg, db.list_roots())) if os.path.isdir(root["path"]) else None
    out["extras_running"] = extras_copier.status().get("running", False)
    return out


@app.get("/api/extras/status")
def extras_status():
    return extras_copier.status()


@app.post("/api/extras/cancel")
def extras_cancel():
    extras_copier.cancel()
    return {"ok": True}


@app.get("/api/archive/{root_id}/report.csv")
def archive_report(root_id: int, folder: str = ""):
    root = _root_or_404(root_id)
    data = archive.report_csv(root, _scoped_files(root_id, folder))
    return StreamingResponse(iter([data]), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": 'attachment; filename="raport_archiwum.csv"'})


@app.post("/api/archive/{root_id}/write-report")
def archive_write_report(root_id: int):
    """Zapisuje raport skąd → dokąd w folderze docelowym – zostaje razem z archiwum."""
    root = _root_or_404(root_id)
    out_dir = resolve_output_dir(root["path"], root.get("output_dir"))
    if not os.path.isdir(out_dir):
        raise HTTPException(400, "Folder docelowy jeszcze nie istnieje")
    path = os.path.join(out_dir, "_gyvt_raport.csv")
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(archive.report_csv(root, db.list_files(root_id)))
    return {"path": path}


@app.get("/api/files/{file_id}/plan")
def file_plan(file_id: int):
    rows = db.list_files(file_ids=[file_id])
    if not rows:
        raise HTTPException(404, "Nie ma takiego pliku")
    f = rows[0]
    root = _root_or_404(f["root_id"])
    s = encode_queue.settings()
    return archive.file_target(f, root, db.get_probe(file_id), s["container"], s.get("name_suffix") or "")


# ------------------------------------------------------------------ backups
@app.get("/api/backups")
def backups_list():
    global _restore_message
    message, _restore_message = _restore_message, None  # komunikat o przywróceniu – pokaż tylko raz
    return {"backups": backup.list_backups(), "folder": str(backup.BACKUP_DIR),
            "pending_restore": backup.pending_restore(), "restored_message": message,
            "database": str(DATA_DIR / "gyvt.sqlite3")}


@app.post("/api/backups")
def backups_create():
    b = backup.create_backup("manual")
    if not b:
        raise HTTPException(500, "Nie udało się utworzyć kopii")
    return b


@app.post("/api/backups/{name}/restore")
def backups_restore(name: str):
    try:
        backup.schedule_restore(name)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True}


@app.post("/api/backups/cancel-restore")
def backups_cancel_restore():
    backup.cancel_restore()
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
    # Dopisujemy wersję do adresów CSS/JS – po aktualizacji przeglądarka musi pobrać nowe pliki,
    # zamiast składać nową stronę ze starych, zapamiętanych stylów i skryptów.
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for asset in ("/static/style.css", "/static/app.js"):
        html = html.replace(f'"{asset}"', f'"{asset}?v={__version__}"')
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.middleware("http")
async def no_stale_static(request, call_next):
    """Pliki panelu zawsze sprawdzane z serwerem (bez zmian → szybka odpowiedź 304)."""
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
