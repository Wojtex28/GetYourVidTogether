"""Sprawdzenie udziału: czy w folderze docelowym naprawdę jest wszystko, co powinno.

Dla każdego nagrania z udziału:
  - czy jest w archiwum (skompresowane albo kopia bez zmian),
  - czy plik istnieje i ma dokładnie taki rozmiar, jaki zapisaliśmy po kodowaniu / jak oryginał,
  - czy data modyfikacji zgadza się z oryginałem,
  - (dokładne) czy ffprobe czyta wynik i zgadza się długość oraz ścieżki z oryginałem.
Do tego przegląd folderu docelowego: pliki, o których aplikacja nic nie wie (np. ręcznie przemianowane wyniki –
jeśli rozmiar co do bajta zgadza się z brakującym wynikiem, proponujemy przyjęcie nowej nazwy).

Tylko czyta. Jedyne zmiany robią osobne, ręcznie wywoływane akcje (przyjęcie nowej nazwy = zapis w bazie,
poprawka daty = data pliku w folderze docelowym). Oryginałów nic tu nie zmienia.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import archive, extras, verify, visual
from .encoding import PART_MARK, is_inside, resolve_output_dir, same_file
from .ffmpeg import ProbeError, probe

log = logging.getLogger(__name__)

DATE_TOLERANCE = 2.0  # s – FAT/NAS zaokrąglają czas modyfikacji
IGNORED_EXTRA = {"_gyvt_raport.csv", "thumbs.db", "desktop.ini"}

LABELS = {
    "not_in_archive": "Nie ma w archiwum",
    "missing": "Brak pliku w folderze docelowym",
    "size": "Inny rozmiar niż zapisany",
    "unreadable": "Nie da się odczytać pliku",
    "structure": "Nie zgadza się z oryginałem",
    "date": "Inna data niż oryginał",
    "visual": "Obraz niezgodny z oryginałem",
}


def _key(p: str | os.PathLike) -> str:
    return os.path.normcase(os.path.abspath(p))


class ShareValidator:
    def __init__(self, db, ffprobe_path: Callable[[], str | None], cfg: dict | None = None,
                 ffmpeg_path: Callable[[], str | None] | None = None):
        self.db = db
        self.cfg = cfg
        self._ffprobe = ffprobe_path
        self._ffmpeg = ffmpeg_path or (lambda: None)
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._cancel = False
        self.state: dict[str, Any] = {"running": False}

    # ------------------------------------------------------------------ API
    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self.state)

    def start(self, root: dict, deep: bool, visual_check: bool = False) -> dict[str, Any]:
        with self._lock:
            if self.state.get("running"):
                raise RuntimeError("Sprawdzanie innego udziału już trwa")
            self._cancel = False
            deep = deep or visual_check
            self.state = {"running": True, "root_id": root["id"], "root": root["path"], "deep": deep,
                          "visual": visual_check,
                          "done": 0, "total": 0, "phase": "Przygotowuję…", "started_at": time.time()}
            self._thread = threading.Thread(target=self._run, args=(root, deep, visual_check), daemon=True,
                                            name="validate")
            self._thread.start()
            return dict(self.state)

    def cancel(self) -> None:
        self._cancel = True

    def last(self, root_id: int) -> dict | None:
        return self.db.get_settings().get(f"validation:{root_id}")

    def save(self, root_id: int, result: dict) -> None:
        self.db.set_settings({f"validation:{root_id}": result})

    # ------------------------------------------------------------------ praca
    def _set(self, **kw: Any) -> None:
        with self._lock:
            self.state.update(kw)

    def _run(self, root: dict, deep: bool, visual_check: bool = False) -> None:
        try:
            result = self._validate(root, deep, visual_check)
            if result is None:
                self._set(running=False, cancelled=True, phase="Przerwane")
                return
            self.save(root["id"], result)
            self._set(running=False, finished_at=time.time(), phase="Gotowe", result_ok=result["ok_all"])
        except Exception as exc:  # noqa: BLE001 – pokaż błąd w UI zamiast cicho umrzeć
            log.exception("Sprawdzanie udziału nie powiodło się")
            self._set(running=False, error=str(exc), phase="Błąd")

    def _validate(self, root: dict, deep: bool, visual_check: bool = False) -> dict | None:
        out_dir = resolve_output_dir(root["path"], root.get("output_dir"))
        files = self.db.list_files(root["id"])
        self._set(total=len(files), phase="Sprawdzam nagrania…")
        ffprobe = self._ffprobe() if deep else None
        ffmpeg = self._ffmpeg() if visual_check else None
        suspects: list[dict] = []  # bez oryginału nie da się porównać – nagrania z uszkodzonym oryginałem do obejrzenia

        problems: list[dict] = []
        dates: list[dict] = []
        expected: dict[str, int] = {}  # ścieżka wyniku → id pliku (żeby rozpoznać „swoje” pliki w folderze)
        ok = 0

        for i, f in enumerate(files):
            if self._cancel:
                return None
            if i % 20 == 0:
                self._set(done=i, current=f["rel_path"])
            st = archive.classify(f, out_dir)
            # wszystkie znane ścieżki wyników tego pliku – także z nieudanych/niezweryfikowanych kodowań
            for p in (f.get("job_output"), f.get("archive_output")):
                if p:
                    expected[_key(p)] = f["id"]
                    expected[_key(Path(p).with_name(Path(p).stem + PART_MARK + Path(p).suffix))] = f["id"]

            base = {"file_id": f["id"], "rel_path": f["rel_path"], "source": f["path"]}
            if st in ("ready", "missing"):
                target, want_size, kind = f.get("job_output"), f.get("job_out_size"), "encode"
            elif st == "copied":
                target, want_size, kind = f.get("archive_output"), f.get("size"), "copy"
            else:
                problems.append({**base, "kind": "not_in_archive", "label": LABELS["not_in_archive"],
                                 "detail": archive.STATES[st]["label"], "target": ""})
                continue
            item = {**base, "target": target or "", "job_kind": kind, "expected_size": int(want_size or 0)}

            if not target or not os.path.exists(target):
                problems.append({**item, "kind": "missing", "label": LABELS["missing"],
                                 "detail": "Plik nie istnieje pod zapisaną nazwą"})
                continue
            try:
                size = os.path.getsize(target)
                out_mtime = os.path.getmtime(target)
            except OSError as exc:
                problems.append({**item, "kind": "unreadable", "label": LABELS["unreadable"], "detail": str(exc)})
                continue
            if want_size and size != int(want_size):
                problems.append({**item, "kind": "size", "label": LABELS["size"],
                                 "detail": f"jest {_num(size)} B, powinno być {_num(int(want_size))} B"})
                continue

            if deep and ffprobe and (kind == "encode" or f.get("probe_ok")):
                try:
                    out_probe = probe(ffprobe, target)
                except ProbeError as exc:
                    problems.append({**item, "kind": "unreadable", "label": LABELS["unreadable"], "detail": str(exc)})
                    continue
                src_probe = self.db.get_probe(f["id"])
                if src_probe:
                    if kind == "encode":
                        job = self.db.get_job(f["job_id"]) if f.get("job_id") else None
                        codec = verify.expected_codec((job or {}).get("encoder") or "av1_nvenc")
                        issues = verify.check_structure(out_probe, src_probe, codec)
                    else:
                        issues = verify.check_structure(out_probe, src_probe,
                                                        _first_video_codec(src_probe) or "")
                    if issues:
                        problems.append({**item, "kind": "structure", "label": LABELS["structure"],
                                         "detail": "; ".join(issues)})
                        continue

            if visual_check and kind == "encode":
                if ffmpeg and os.path.exists(f["path"]):
                    self._set(current=f["rel_path"] + " – porównuję obraz")
                    res = visual.compare(ffmpeg, f["path"], target, float(f.get("duration") or 0))
                    if res.get("checked") and not res["ok"]:
                        problems.append({**item, "kind": "visual", "label": LABELS["visual"],
                                         "detail": visual.describe(res)})
                        continue
                else:
                    job = self.db.get_job(f["job_id"]) if f.get("job_id") else None
                    if job and "uszkodzone klatki obrazu" in (job.get("notes_json") or ""):
                        suspects.append({**item, "detail": "oryginał miał uszkodzone klatki – obejrzyj wynik"})

            src_mtime = _mtime(f["path"]) or f.get("mtime")
            if src_mtime and abs(out_mtime - float(src_mtime)) > DATE_TOLERANCE:
                dates.append({**item, "kind": "date", "label": LABELS["date"],
                              "detail": f"oryginał {_fmt(src_mtime)}, archiwum {_fmt(out_mtime)}"})
            ok += 1

        # pozostałe pliki (nie-wideo) i foldery udziału
        other: dict[str, Any] = {"total": 0, "ok": 0, "dirs_total": 0, "missing": [], "missing_dirs": [],
                                 "new_videos": []}
        if self.cfg is not None:
            self._set(done=len(files), phase="Sprawdzam pozostałe pliki i foldery…", current="")
            closed = json.loads(root.get("closed_json") or "null")
            if closed is not None and root.get("closed_at"):  # zakończony udział: lista z chwili zakończenia
                ep = extras.plan_from_snapshot(out_dir, closed.get("extras") or {})
            else:
                ep = extras.plan(root, files, self.cfg, self.db.list_roots())
                if closed is not None and ep["total"] == 0:
                    # ponownie otwarty udział bez oryginałów – pozostałe pliki znamy z listy z chwili zakończenia
                    ep = extras.plan_from_snapshot(out_dir, closed.get("extras") or {})
            for it in ep["done_items"] + ep["conflicts"]:
                expected[_key(it["target"])] = -1
            other = {
                "total": ep["total"], "ok": ep["done"], "dirs_total": ep["dirs_total"],
                "missing": [{"rel_path": i["rel_path"], "size": i["size"], "kind": "missing",
                             "detail": "Nie ma w archiwum"} for i in ep["to_copy"]]
                + [{"rel_path": i["rel_path"], "size": i["size"], "kind": "size",
                    "detail": "W archiwum jest plik o tej nazwie, ale z innym rozmiarem"} for i in ep["conflicts"]],
                "missing_dirs": ep["missing_dirs"],
                "new_videos": ep["new_videos"],
            }
        if self._cancel:
            return None

        self._set(done=len(files), phase="Przeglądam folder docelowy…", current="")
        unknown = self._extras(out_dir, expected)
        if unknown is None:
            return None
        self._match_renamed(problems, unknown)

        result = {
            "root_id": root["id"], "root": root["path"], "output": out_dir, "deep": deep, "visual": visual_check,
            "suspects": suspects,
            "checked_at": time.time(), "total": len(files), "ok": ok,
            "problems": problems, "dates": dates, "extras": unknown, "other": other,
        }
        result["ok_all"] = _ok_all(result)
        return result

    def _extras(self, out_dir: str, expected: dict[str, int]) -> list[dict] | None:
        """Pliki w folderze docelowym, których aplikacja nie zna."""
        extras: list[dict] = []
        if not os.path.isdir(out_dir):
            return extras
        for dirpath, _dirs, names in os.walk(out_dir):
            if self._cancel:
                return None
            for n in names:
                p = os.path.join(dirpath, n)
                if _key(p) in expected or n.lower() in IGNORED_EXTRA:
                    continue
                try:
                    size = os.path.getsize(p)
                except OSError:
                    size = 0
                kind = "part" if PART_MARK in n else "unknown"
                extras.append({"path": p, "rel_path": os.path.relpath(p, out_dir), "size": size, "kind": kind})
        return extras

    @staticmethod
    def _match_renamed(problems: list[dict], extras: list[dict]) -> None:
        """Brakujący wynik + nieznany plik o identycznym rozmiarze = prawdopodobnie przemianowany ręcznie."""
        by_size: dict[int, list[dict]] = {}
        for e in extras:
            if e["kind"] == "unknown" and e["size"] > 0:
                by_size.setdefault(e["size"], []).append(e)
        wanted: dict[int, int] = {}
        for p in problems:
            if p["kind"] == "missing" and p.get("expected_size"):
                wanted[p["expected_size"]] = wanted.get(p["expected_size"], 0) + 1
        for p in problems:
            size = p.get("expected_size") or 0
            cands = by_size.get(size, [])
            if p["kind"] != "missing" or not size or len(cands) != 1 or wanted.get(size) != 1:
                continue
            e = cands[0]
            p["candidate"] = e["path"]
            p["detail"] = "Znaleziony pod inną nazwą (ten sam rozmiar co do bajta)"
            e["matched_file_id"] = p["file_id"]


# ---------------------------------------------------------------------- naprawy (ręczne)
def relink(db, root: dict, result: dict, file_ids: list[int]) -> int:
    """Przyjmuje nowe nazwy znalezionych plików – zmienia tylko zapis w bazie."""
    out_dir = resolve_output_dir(root["path"], root.get("output_dir"))
    done = 0
    for p in result.get("problems", []):
        cand = p.get("candidate")
        if p["file_id"] not in file_ids or not cand:
            continue
        if not os.path.exists(cand) or not is_inside(cand, out_dir) or same_file(cand, p["source"]):
            continue
        if os.path.getsize(cand) != p.get("expected_size"):
            continue
        job = db.latest_job(p["file_id"], ("encode",) if p.get("job_kind") == "encode" else ("copy",))
        if not job:
            continue
        db.update_job(job["id"], output_path=cand)
        p["resolved"] = True
        done += 1
    _drop_resolved(result)
    return done


def fix_dates(root: dict, result: dict, file_ids: list[int]) -> int:
    """Ustawia daty pliku w archiwum jak w oryginale (oryginał tylko czytany)."""
    from .filetimes import copy_times
    out_dir = resolve_output_dir(root["path"], root.get("output_dir"))
    done = 0
    for d in result.get("dates", []):
        tgt = d.get("target")
        if d["file_id"] not in file_ids or not tgt or not os.path.exists(tgt) or not os.path.exists(d["source"]):
            continue
        if not is_inside(tgt, out_dir) or same_file(tgt, d["source"]):
            continue
        try:
            copy_times(d["source"], tgt)
        except OSError:
            continue
        d["resolved"] = True
        done += 1
    _drop_resolved(result)
    return done


def _drop_resolved(result: dict) -> None:
    resolved_paths = {p["candidate"] for p in result.get("problems", []) if p.get("resolved") and p.get("candidate")}
    result["ok"] = result.get("ok", 0) + sum(1 for p in result.get("problems", []) if p.get("resolved"))
    result["problems"] = [p for p in result.get("problems", []) if not p.get("resolved")]
    result["dates"] = [d for d in result.get("dates", []) if not d.get("resolved")]
    result["extras"] = [e for e in result.get("extras", []) if e["path"] not in resolved_paths]
    result["ok_all"] = _ok_all(result)


def _ok_all(result: dict) -> bool:
    other = result.get("other") or {}
    return (not result["problems"] and not result["dates"]
            and not any(e["kind"] == "part" for e in result["extras"])
            and not other.get("missing") and not other.get("missing_dirs") and not other.get("new_videos"))


def _first_video_codec(pr: dict) -> str | None:
    for s in pr.get("streams") or []:
        if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic"):
            return (s.get("codec_name") or "").lower()
    return None


def _num(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def _mtime(path: str) -> float | None:
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def _fmt(ts: float) -> str:
    return time.strftime("%d.%m.%Y %H:%M:%S", time.localtime(float(ts)))
