"""Skanowanie katalogu w tle: szuka nagrań, czyta je ffprobe i zapisuje wyniki analizy."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from . import analyzer
from .db import Database
from .encoding import ROOT_OUTPUT_NAME, STAGING_DIR_NAME, resolve_output_dir
from .ffmpeg import ProbeError, find_binaries, probe, summarize

log = logging.getLogger("gyvt.scan")


def walk_videos(root: str, extensions: set[str], skip_dirs: set[str],
                cancel: threading.Event, skip_paths: set[str] | None = None) -> list[str]:
    """skip_dirs – nazwy folderów do pominięcia; skip_paths – pełne ścieżki (np. foldery docelowe,
    żeby wyniki kompresji nie wracały do raportu jako "nowe nagrania")."""
    found: list[str] = []
    skip_paths = skip_paths or set()
    stack = [root]
    while stack and not cancel.is_set():
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if (entry.name.lower() not in skip_dirs and not entry.name.startswith(".")
                                    and os.path.normcase(os.path.abspath(entry.path)) not in skip_paths):
                                stack.append(entry.path)
                        elif entry.is_file() and os.path.splitext(entry.name)[1].lower() in extensions:
                            found.append(entry.path)
                    except OSError:
                        continue
        except OSError as exc:
            log.warning("Nie mogę odczytać folderu %s: %s", current, exc)
    found.sort()
    return found


class Scanner:
    """Jeden skan naraz. Stan dostępny przez status() – UI odpytuje go co sekundę."""

    def __init__(self, db: Database, cfg: dict):
        self.db = db
        self.cfg = cfg
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._state: dict[str, Any] = {"running": False}

    def _calibration(self) -> dict | None:
        return self.db.get_settings().get("calibration")

    def status(self) -> dict[str, Any]:
        with self._lock:
            s = dict(self._state)
        if s.get("running") and s.get("started_at"):
            s["elapsed"] = time.time() - s["started_at"]
        return s

    def _update(self, **kw: Any) -> None:
        with self._lock:
            self._state.update(kw)

    def start(self, root: str, force: bool = False) -> dict[str, Any]:
        root = os.path.normpath(root.strip().strip('"'))
        if not os.path.isdir(root):
            raise ValueError(f"Folder nie istnieje lub jest niedostępny: {root}")
        bins = find_binaries(self.cfg)
        if not bins.ffprobe:
            raise ValueError("Nie znaleziono ffprobe – sprawdź zakładkę Diagnostyka")
        with self._lock:
            if self._state.get("running"):
                raise RuntimeError("Skan już trwa")
            self._cancel.clear()
            self._state = {
                "running": True, "phase": "listing", "root": root, "root_id": None,
                "total": 0, "done": 0, "probed": 0, "reused": 0, "errors": 0,
                "removed": 0, "current": None, "started_at": time.time(),
                "finished_at": None, "cancelled": False, "message": None,
            }
        self._thread = threading.Thread(target=self._run, args=(root, force, bins.ffprobe),
                                        name="scanner", daemon=True)
        self._thread.start()
        return self.status()

    def cancel(self) -> None:
        self._cancel.set()

    # ------------------------------------------------------------------ worker
    def _run(self, root: str, force: bool, ffprobe: str) -> None:
        try:
            self._scan(root, force, ffprobe)
        except Exception as exc:  # nie chcemy, żeby wątek umarł po cichu
            log.exception("Skan przerwany błędem")
            self._update(message=f"Błąd skanu: {exc}")
        finally:
            self._update(running=False, phase="done", current=None, finished_at=time.time(),
                         cancelled=self._cancel.is_set())

    def _scan(self, root: str, force: bool, ffprobe: str) -> None:
        scfg = self.cfg["scan"]
        extensions = {e.lower() for e in scfg["extensions"]}
        skip_dirs = {d.lower() for d in scfg["skip_dirs"]}

        root_id = self.db.upsert_root(root)
        self._update(root_id=root_id)

        skip_dirs |= {STAGING_DIR_NAME.lower(), ROOT_OUTPUT_NAME.lower()}
        skip_paths = {os.path.normcase(os.path.abspath(resolve_output_dir(r["path"], r.get("output_dir"))))
                      for r in self.db.list_roots()}
        paths = walk_videos(root, extensions, skip_dirs, self._cancel, skip_paths)
        if self._cancel.is_set():
            return
        self._update(total=len(paths), phase="probing")

        known = self.db.known_files(root_id)
        to_probe: list[tuple[str, os.stat_result]] = []
        reused = 0
        for p in paths:
            try:
                st = os.stat(p)
            except OSError:
                continue
            prev = known.get(p)
            if not force and prev and prev[0] == st.st_size and abs(prev[1] - st.st_mtime) < 1 and prev[2]:
                reused += 1
                continue
            to_probe.append((p, st))
        self._update(reused=reused, done=reused)

        workers = max(1, int(scfg.get("workers", 4)))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="probe") as pool:
            futures = {}
            for p, st in to_probe:
                if self._cancel.is_set():
                    break
                futures[pool.submit(self._probe_one, ffprobe, root, root_id, p, st)] = p
            for fut in as_completed(futures):
                ok = fut.result()
                with self._lock:
                    self._state["done"] += 1
                    self._state["probed"] += 1
                    if not ok:
                        self._state["errors"] += 1
                    self._state["current"] = os.path.relpath(futures[fut], root)
                if self._cancel.is_set():
                    for f in futures:
                        f.cancel()
                    break

        if not self._cancel.is_set():
            # Udział ponownie otwarty po zakończeniu: oryginały mogły zostać celowo usunięte – brak pliku na dysku
            # nie znaczy wtedy, że nagranie zniknęło (jest w archiwum). Nie usuwamy go z pamięci aplikacji.
            removed = 0 if self.db.was_closed(root_id) else self.db.remove_missing(root_id, paths)
            self._update(removed=removed)
            # Pliki odczytane wcześniej analizujemy ponownie z zapisanych danych –
            # dzięki temu zmiana progów w configu działa bez ponownego czytania dysku.
            self.db.update_analysis([
                (fid, analyzer.analyze(info, size, self.cfg, self._calibration()))
                for fid, size, info in self.db.infos_for_root(root_id)
            ])
            self.db.touch_root(root_id)

    def _probe_one(self, ffprobe: str, root: str, root_id: int, path: str, st: os.stat_result) -> bool:
        if self._cancel.is_set():
            return True
        row: dict[str, Any] = {
            "root_id": root_id, "path": path, "rel_path": os.path.relpath(path, root),
            "size": st.st_size, "mtime": st.st_mtime, "scanned_at": time.time(),
        }
        try:
            raw = probe(ffprobe, path)
            info = summarize(raw, st.st_size)
            result = analyzer.analyze(info, st.st_size, self.cfg, self._calibration())
            row.update({
                "probe_ok": 1, "probe_error": None,
                "info_json": json.dumps(info), "probe_json": json.dumps(raw),
                "container": info.get("container"), "vcodec": info.get("vcodec"),
                "width": info.get("width"), "height": info.get("height"), "fps": info.get("fps"),
                "duration": info.get("duration"), "video_bitrate": info.get("video_bitrate"),
                "total_bitrate": info.get("total_bitrate"), "bit_depth": info.get("bit_depth"),
                "hdr": int(bool(info.get("hdr"))), "vfr": int(bool(info.get("vfr"))),
                "audio_tracks": info.get("audio_tracks"), "subtitle_tracks": info.get("subtitle_tracks"),
                "bpp": result.get("bpp"), "est_size": result.get("est_size"),
                "est_saving": result.get("est_saving"), "recommendation": result["recommendation"],
                "reason": result["reason"], "notes_json": json.dumps(result.get("notes", [])),
                "selected": int(result["recommendation"] == analyzer.REC_COMPRESS),
            })
            ok = True
        except ProbeError as exc:
            row.update({
                "probe_ok": 0, "probe_error": str(exc), "info_json": None, "probe_json": None,
                "recommendation": analyzer.REC_ERROR, "reason": f"Błąd odczytu: {exc}",
                "notes_json": "[]", "selected": 0,
                "container": None, "vcodec": None, "width": None, "height": None, "fps": None,
                "duration": None, "video_bitrate": None, "total_bitrate": None, "bit_depth": None,
                "hdr": 0, "vfr": 0, "audio_tracks": None, "subtitle_tracks": None,
                "bpp": None, "est_size": None, "est_saving": None,
            })
            ok = False
        self.db.save_file(row)
        return ok
