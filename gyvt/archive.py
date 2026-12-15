"""Kompletowanie archiwum: w jakim stanie jest każde nagranie względem folderu docelowego.

Cel: w folderze docelowym ma się znaleźć KAŻDE nagranie ze skanowanego folderu –
albo jako zweryfikowany plik po kompresji, albo jako niezmieniona kopia oryginału
(dla plików, których nie warto kompresować). Oryginałów nigdy nie ruszamy.
"""

from __future__ import annotations

import csv
import io
import os
from pathlib import Path
from typing import Any

from .encoding import STAGING_DIR_NAME, choose_container, is_inside, output_path, resolve_output_dir

# kolejność = kolejność wyświetlania
STATES: dict[str, dict[str, Any]] = {
    "ready":         {"label": "Skompresowane i zweryfikowane", "group": "done"},
    "copied":        {"label": "Skopiowane bez zmian", "group": "done"},
    "in_progress":   {"label": "W kolejce / w trakcie", "group": "progress"},
    "to_copy":       {"label": "Do skopiowania bez zmian (nie warto kompresować / nieczytelne)", "group": "todo"},
    "to_move":       {"label": "Do przeniesienia z _gyvt_staging (wyniki z v0.2)", "group": "todo"},
    "needs_verify":  {"label": "Zakodowane, czekają na weryfikację", "group": "attention"},
    "verify_failed": {"label": "Weryfikacja nieudana – do ponownego kodowania", "group": "attention"},
    "encode_failed": {"label": "Kodowanie nieudane", "group": "attention"},
    "copy_failed":   {"label": "Kopiowanie nieudane", "group": "attention"},
    "missing":       {"label": "Wynik zniknął z folderu docelowego", "group": "attention"},
    "pending":       {"label": "Czekają na kompresję", "group": "pending"},
}

CSV_STATE = {k: v["label"] for k, v in STATES.items()}


def classify(f: dict, out_dir: str) -> str:
    """Stan pliku (wiersz z db.list_files) względem folderu docelowego."""
    if f.get("archive_status") in ("queued", "running") or f.get("job_status") in ("queued", "running"):
        return "in_progress"
    if f.get("job_status") == "done":
        out = f.get("job_output")
        if f.get("verify_status") == "passed":
            if out and is_inside(out, out_dir):
                return "ready" if os.path.exists(out) else "missing"
            return "to_move" if out and os.path.exists(out) else "missing"
        if f.get("verify_status") == "failed":
            return "verify_failed"
        return "needs_verify"
    if f.get("archive_kind") == "copy" and f.get("archive_status") == "done":
        out = f.get("archive_output")
        if out and os.path.exists(out):
            return "copied"
    if f.get("archive_kind") == "copy" and f.get("archive_status") == "failed":
        return "copy_failed"
    if f.get("job_status") == "failed":
        return "verify_failed" if f.get("verify_status") == "failed" else "encode_failed"
    if f.get("recommendation") in ("skip", "error"):
        return "to_copy"
    return "pending"


def output_size(f: dict, state: str) -> int:
    """Ile plik zajmuje (albo zajmie) w folderze docelowym."""
    if state == "ready" or state == "to_move":
        return int(f.get("job_out_size") or 0)
    if state in ("copied", "to_copy"):
        return int(f.get("size") or 0)
    return int(f.get("sample_est_size") or f.get("est_size") or f.get("size") or 0)


def plan(root: dict, files: list[dict]) -> dict[str, Any]:
    out_dir = resolve_output_dir(root["path"], root.get("output_dir"))
    summary = {k: {"count": 0, "source_size": 0, "output_size": 0, "examples": []} for k in STATES}
    per_file: dict[int, str] = {}
    for f in files:
        st = classify(f, out_dir)
        per_file[f["id"]] = st
        s = summary[st]
        s["count"] += 1
        s["source_size"] += int(f.get("size") or 0)
        s["output_size"] += output_size(f, st)
        if len(s["examples"]) < 5:
            # przy nieudanych – od razu powód, żeby nie trzeba było szukać w Kolejce
            why = (f.get("archive_error") if st == "copy_failed"
                   else f.get("job_error") if st in ("encode_failed", "verify_failed") else None)
            s["examples"].append(f["rel_path"] + (f" – {why}" if why else ""))
    total = len(files)
    done = summary["ready"]["count"] + summary["copied"]["count"]
    legacy = os.path.join(root["path"], STAGING_DIR_NAME)
    return {
        "root": root["path"],
        "output": out_dir,
        "output_exists": os.path.isdir(out_dir),
        "legacy_staging": legacy if os.path.isdir(legacy) else None,
        "total": total,
        "done": done,
        "complete": total > 0 and done == total,
        "source_size": sum(int(f.get("size") or 0) for f in files),
        "archive_size_now": summary["ready"]["output_size"] + summary["copied"]["output_size"],
        "archive_size_projected": sum(s["output_size"] for s in summary.values()),
        "states": [{"key": k, **STATES[k], **summary[k]} for k in STATES],
        "per_file": per_file,
    }


def file_target(f: dict, root: dict, probe: dict | None, container_setting: str,
                suffix: str = "") -> dict[str, Any]:
    """Skąd → dokąd dla jednego pliku (do szczegółów w interfejsie)."""
    out_dir = resolve_output_dir(root["path"], root.get("output_dir"))
    st = classify(f, out_dir)
    if st in ("ready", "missing", "needs_verify", "verify_failed") and f.get("job_output"):
        target, action = f["job_output"], "Skompresowany plik"
    elif st == "to_move" and f.get("job_output"):
        ext = Path(f["job_output"]).suffix.lstrip(".") or "mp4"
        target = str(output_path(out_dir, root["path"], f["rel_path"], ext, suffix))
        action = "Zostanie przeniesiony z _gyvt_staging"
    elif st in ("copied", "to_copy") or (st == "in_progress" and f.get("archive_kind") == "copy"):
        target = f.get("archive_output") or str(Path(out_dir) / f["rel_path"])
        action = "Kopia oryginału bez zmian"
    else:
        ext = choose_container(probe, f["path"], container_setting)[0] if probe else container_setting
        if ext not in ("mp4", "mkv"):
            ext = "mp4"
        target = str(output_path(out_dir, root["path"], f["rel_path"], ext, suffix))
        action = "Po kompresji trafi tu"
    return {"state": st, "state_label": STATES[st]["label"], "source": f["path"], "target": target,
            "action": action, "output_dir": out_dir}


def report_csv(root: dict, files: list[dict]) -> str:
    """Raport skąd → dokąd dla całego folderu (Excel-friendly: BOM, średniki)."""
    out_dir = resolve_output_dir(root["path"], root.get("output_dir"))
    buf = io.StringIO()
    buf.write("﻿")
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Oryginał", "Rozmiar oryginału [MB]", "Stan", "Plik w archiwum", "Rozmiar w archiwum [MB]",
                "Oszczędność [%]", "Uwagi"])
    for f in files:
        st = classify(f, out_dir)
        if st in ("ready", "to_move", "needs_verify", "verify_failed", "missing"):
            target = f.get("job_output") or ""
        elif st == "copied":
            target = f.get("archive_output") or ""
        else:
            target = ""
        size = int(f.get("size") or 0)
        out = output_size(f, st) if st in ("ready", "copied", "to_move") else 0
        saving = f"{(1 - out / size) * 100:.0f}" if out and size else ""
        note = f.get("verify_error") or f.get("job_error") or f.get("archive_error") or ""
        w.writerow([f["path"], f"{size / 1e6:.1f}".replace(".", ","), CSV_STATE[st], target,
                    f"{out / 1e6:.1f}".replace(".", ",") if out else "", saving, note])
    return buf.getvalue()


def preview(root: dict, files: list[dict], suffix: str = "") -> dict[str, Any]:
    """Dokładna lista tego, co zrobi „Dokończ archiwum” dla całego udziału (okno potwierdzenia)."""
    out_dir = resolve_output_dir(root["path"], root.get("output_dir"))
    groups: dict[str, list[dict]] = {k: [] for k in STATES}
    for f in files:
        groups[classify(f, out_dir)].append(f)

    def item(f: dict, target: str) -> dict:
        return {"id": f["id"], "rel_path": f["rel_path"], "size": int(f.get("size") or 0), "target": target,
                "recommendation": f.get("recommendation")}

    def copy_target(f: dict) -> str:
        return str(Path(out_dir) / f["rel_path"])

    def move_target(f: dict) -> str:
        ext = Path(f.get("job_output") or "x.mp4").suffix.lstrip(".") or "mp4"
        return str(output_path(out_dir, root["path"], f["rel_path"], ext, suffix))

    attention = {k: len(groups[k]) for k in ("verify_failed", "encode_failed", "copy_failed", "missing", "needs_verify")}
    return {
        "root_id": root["id"],
        "root": root["path"],
        "output": out_dir,
        "output_exists": os.path.isdir(out_dir),
        "total": len(files),
        "done": len(groups["ready"]) + len(groups["copied"]),
        "copy": [item(f, copy_target(f)) for f in groups["to_copy"]],
        "move": [item(f, move_target(f)) for f in groups["to_move"]],
        "verify": [item(f, f.get("job_output") or "") for f in groups["needs_verify"]],
        "pending": [item(f, copy_target(f)) for f in groups["pending"]],
        "in_progress": len(groups["in_progress"]),
        "attention": attention,
        "attention_total": sum(attention.values()),
    }
