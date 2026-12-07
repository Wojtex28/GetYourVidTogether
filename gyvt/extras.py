"""Pozostałe pliki udziału (nie-wideo: zrzuty ekranu, opisy itp.) i foldery – żeby archiwum było 1:1 z oryginałem.

Nagrania idą przez kolejkę (kodowanie / kopia). Reszta jest zwykle mała, więc kopiuje ją osobny wątek
w tle: ta sama struktura folderów, bez nadpisywania czegokolwiek, zapis przez `*.gyvt-part` → właściwa nazwa,
daty jak w oryginale. Oryginały są tylko czytane.
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from .encoding import PART_MARK, ROOT_OUTPUT_NAME, STAGING_DIR_NAME, resolve_output_dir
from .filetimes import copy_times

log = logging.getLogger(__name__)

# śmieci systemowe, których nie ma sensu przenosić do archiwum
JUNK_NAMES = {"thumbs.db", "ehthumbs.db", ".ds_store"}
FREE_SPACE_MARGIN = 256 * 1024 * 1024


def _norm(p: str) -> str:
    return os.path.normcase(os.path.abspath(p))


def walk_share(root: dict, files: list[dict], cfg: dict, roots: list[dict]) -> dict[str, Any]:
    """Wszystkie foldery i pliki nie-wideo udziału (te same reguły pomijania co skan)."""
    scfg = cfg["scan"]
    extensions = {e.lower() for e in scfg["extensions"]}
    skip_dirs = {d.lower() for d in scfg["skip_dirs"]} | {STAGING_DIR_NAME.lower(), ROOT_OUTPUT_NAME.lower()}
    skip_paths = {_norm(resolve_output_dir(r["path"], r.get("output_dir"))) for r in roots}
    known = {_norm(f["path"]) for f in files}
    base = root["path"]

    dirs: list[str] = []
    items: list[dict] = []
    new_videos: list[str] = []
    stack = [base]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError as exc:
            log.warning("Nie mogę odczytać folderu %s: %s", current, exc)
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    if (entry.name.lower() in skip_dirs or entry.name.startswith(".")
                            or _norm(entry.path) in skip_paths):
                        continue
                    dirs.append(os.path.relpath(entry.path, base))
                    stack.append(entry.path)
                elif entry.is_file():
                    name = entry.name
                    if os.path.splitext(name)[1].lower() in extensions:
                        if _norm(entry.path) not in known:
                            new_videos.append(os.path.relpath(entry.path, base))
                        continue
                    if name.lower() in JUNK_NAMES or PART_MARK in name:
                        continue
                    st = entry.stat()
                    items.append({"rel_path": os.path.relpath(entry.path, base), "source": entry.path,
                                  "size": st.st_size, "mtime": st.st_mtime})
            except OSError:
                continue
    dirs.sort()
    items.sort(key=lambda x: x["rel_path"].lower())
    new_videos.sort()
    return {"dirs": dirs, "files": items, "new_videos": new_videos}


def plan(root: dict, files: list[dict], cfg: dict, roots: list[dict]) -> dict[str, Any]:
    """Co trzeba zrobić, żeby pozostałe pliki i foldery były w archiwum."""
    out_dir = resolve_output_dir(root["path"], root.get("output_dir"))
    w = walk_share(root, files, cfg, roots)
    to_copy, conflicts, done = [], [], []
    for it in w["files"]:
        target = os.path.join(out_dir, it["rel_path"])
        it = {**it, "target": target}
        if os.path.exists(target):
            try:
                same = os.path.getsize(target) == it["size"]
            except OSError:
                same = False
            (done if same else conflicts).append(it)
        else:
            to_copy.append(it)
    missing_dirs = [d for d in w["dirs"] if not os.path.isdir(os.path.join(out_dir, d))]
    return {
        "output": out_dir,
        "to_copy": to_copy,
        "conflicts": conflicts,
        "done": len(done),
        "done_items": done,
        "total": len(w["files"]),
        "dirs_total": len(w["dirs"]),
        "missing_dirs": missing_dirs,
        "new_videos": w["new_videos"],
    }


def snapshot(p: dict, dirs: list[str]) -> dict:
    """Co z pozostałych plików jest w archiwum – zapamiętane przy zakończeniu udziału (potem oryginałów może nie być)."""
    return {"files": [{"rel_path": i["rel_path"], "size": i["size"]} for i in p["done_items"]], "dirs": dirs}


def plan_from_snapshot(out_dir: str, snap: dict) -> dict[str, Any]:
    """Jak plan(), ale wobec listy zapamiętanej przy zakończeniu udziału (oryginały mogły już zniknąć)."""
    to_copy, conflicts, done = [], [], []
    for it in snap.get("files", []):
        target = os.path.join(out_dir, it["rel_path"])
        it = {**it, "target": target}
        if not os.path.exists(target):
            to_copy.append(it)
        else:
            try:
                same = os.path.getsize(target) == it["size"]
            except OSError:
                same = False
            (done if same else conflicts).append(it)
    dirs = snap.get("dirs", [])
    return {
        "output": out_dir, "to_copy": to_copy, "conflicts": conflicts, "done": len(done), "done_items": done,
        "total": len(snap.get("files", [])), "dirs_total": len(dirs),
        "missing_dirs": [d for d in dirs if not os.path.isdir(os.path.join(out_dir, d))],
        "new_videos": [],
    }


def public(p: dict) -> dict:
    """Wersja planu do UI (bez pełnej listy gotowych)."""
    return {k: v for k, v in p.items() if k != "done_items"}


class ExtrasCopier:
    """Jedno kopiowanie naraz; stan do odpytywania przez UI."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancel = False
        self.state: dict[str, Any] = {"running": False}

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self.state)

    def cancel(self) -> None:
        self._cancel = True

    def start(self, root: dict, p: dict) -> dict[str, Any]:
        with self._lock:
            if self.state.get("running"):
                raise RuntimeError("Kopiowanie pozostałych plików już trwa")
            self._cancel = False
            total_bytes = sum(i["size"] for i in p["to_copy"])
            self.state = {"running": True, "root_id": root["id"], "root": root["path"], "output": p["output"],
                          "files_total": len(p["to_copy"]), "files_done": 0, "bytes_total": total_bytes,
                          "bytes_done": 0, "dirs_created": 0, "errors": [], "skipped": 0,
                          "current": "", "started_at": time.time()}
        threading.Thread(target=self._run, args=(p,), daemon=True, name="extras-copy").start()
        return self.status()

    def _set(self, **kw: Any) -> None:
        with self._lock:
            self.state.update(kw)

    def _error(self, rel: str, msg: str) -> None:
        with self._lock:
            self.state["errors"].append({"rel_path": rel, "error": msg})

    def _run(self, p: dict) -> None:
        out_dir = Path(p["output"])
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            need = self.state["bytes_total"]
            if need and shutil.disk_usage(out_dir).free < need + FREE_SPACE_MARGIN:
                self._set(running=False, finished_at=time.time(),
                          error="Za mało miejsca na dysku docelowym")
                return
            created = 0
            for d in p["missing_dirs"]:
                try:
                    (out_dir / d).mkdir(parents=True, exist_ok=True)
                    created += 1
                except OSError as exc:
                    self._error(d, f"Nie udało się utworzyć folderu: {exc}")
            self._set(dirs_created=created)

            for it in p["to_copy"]:
                if self._cancel:
                    self._set(running=False, cancelled=True, finished_at=time.time())
                    return
                self._set(current=it["rel_path"])
                self._copy_one(it)
            self._set(running=False, finished_at=time.time(), current="")
        except Exception as exc:  # noqa: BLE001
            log.exception("Kopiowanie pozostałych plików nie powiodło się")
            self._set(running=False, finished_at=time.time(), error=str(exc))

    def _copy_one(self, it: dict) -> None:
        src, dst = Path(it["source"]), Path(it["target"])
        part = dst.with_name(dst.name + PART_MARK)
        try:
            if dst.exists():  # pojawił się w międzyczasie – nie nadpisujemy
                if dst.stat().st_size != it["size"]:
                    self._error(it["rel_path"], "W archiwum jest już inny plik o tej nazwie – nie nadpisuję")
                else:
                    with self._lock:
                        self.state["skipped"] += 1
                return
            dst.parent.mkdir(parents=True, exist_ok=True)
            with open(src, "rb") as fin, open(part, "wb") as fout:
                while True:
                    if self._cancel:
                        break
                    buf = fin.read(4 * 1024 * 1024)
                    if not buf:
                        break
                    fout.write(buf)
                    with self._lock:
                        self.state["bytes_done"] += len(buf)
            if self._cancel:
                part.unlink(missing_ok=True)
                return
            if part.stat().st_size != src.stat().st_size:
                part.unlink(missing_ok=True)
                self._error(it["rel_path"], "Rozmiar kopii nie zgadza się z oryginałem")
                return
            os.replace(part, dst)
            copy_times(src, dst)
            with self._lock:
                self.state["files_done"] += 1
        except OSError as exc:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            self._error(it["rel_path"], str(exc))
