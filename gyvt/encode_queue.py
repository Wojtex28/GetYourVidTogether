"""Kolejka kodowania: jeden worker w tle, który koduje pliki po kolei.

- Próbki (20 s ze środka nagrania) mają pierwszeństwo i działają też przy wstrzymanej kolejce.
- Wynik powstaje najpierw jako *.gyvt-part.mkv i dopiero po udanym zakończeniu dostaje
  właściwą nazwę – w _gyvt_staging nigdy nie leży niedokończony plik pod "dobrą" nazwą.
- Po restarcie aplikacji przerwane zadanie wraca do kolejki, a kolejka czeka na "Start".
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from . import analyzer
from .db import Database
from .diagnostics import Diagnostics, _explain_error
from .encoding import (QUALITY_PRESETS, SUPPORTED_ENCODERS, build_command, part_path,
                       remove_quietly, staging_path)
from .ffmpeg import find_binaries, popen, run

log = logging.getLogger("gyvt.queue")

SAMPLE_SECONDS = 20.0
FREE_SPACE_MARGIN = 512 * 1024 * 1024  # zapas na dysku docelowym ponad szacowany rozmiar

DEFAULT_SETTINGS = {"encoder": "auto", "quality": "balanced", "low_priority": True}


class EncodeQueue:
    def __init__(self, db: Database, cfg: dict, diagnostics: Diagnostics, samples_dir: Path):
        self.db = db
        self.cfg = cfg
        self.diagnostics = diagnostics
        self.samples_dir = samples_dir
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._running = False
        self._proc: subprocess.Popen | None = None
        self._abort: str | None = None  # None | "requeue" | "cancel"
        self._current: dict[str, Any] | None = None
        self._message: dict[str, str] | None = None

        for job in db.reset_interrupted():
            if job.get("output_path"):
                remove_quietly(part_path(Path(job["output_path"])))
        threading.Thread(target=self._loop, name="encode-queue", daemon=True).start()

    # ------------------------------------------------------------------ ustawienia
    def settings(self) -> dict[str, Any]:
        s = {**DEFAULT_SETTINGS, **self.db.get_settings()}
        if s["quality"] not in QUALITY_PRESETS:
            s["quality"] = "balanced"
        return s

    def update_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        clean: dict[str, Any] = {}
        if "encoder" in values:
            if values["encoder"] != "auto" and values["encoder"] not in SUPPORTED_ENCODERS:
                raise ValueError("Nieznany enkoder")
            clean["encoder"] = values["encoder"]
        if "quality" in values:
            if values["quality"] not in QUALITY_PRESETS:
                raise ValueError("Nieznany poziom jakości")
            clean["quality"] = values["quality"]
        if "low_priority" in values:
            clean["low_priority"] = bool(values["low_priority"])
        self.db.set_settings(clean)
        return self.settings()

    def _diag_encoders(self) -> dict[str, dict]:
        result = (self.diagnostics.status() or {}).get("result") or {}
        return {e["name"]: e for e in result.get("encoders", [])}

    def resolve_encoder(self) -> tuple[str | None, bool, str | None]:
        """(enkoder, 10-bit, ostrzeżenie). 'auto' = polecany z diagnostyki, a bez niej SVT-AV1."""
        chosen = self.settings()["encoder"]
        diag = self._diag_encoders()
        result = (self.diagnostics.status() or {}).get("result") or {}
        if chosen == "auto":
            chosen = result.get("recommended") or "libsvtav1"
        entry = diag.get(chosen)
        if entry is not None and not entry.get("works"):
            return None, False, f"Enkoder {chosen} nie działa na tym komputerze (zakładka Diagnostyka)"
        ten_bit = entry.get("ten_bit", True) if entry else True
        return chosen, ten_bit, None

    # ------------------------------------------------------------------ sterowanie
    def start(self) -> None:
        with self._lock:
            self._running = True
            self._message = None
        self._wake.set()

    def pause(self) -> None:
        with self._lock:
            self._running = False

    def stop_current(self) -> None:
        """Przerywa bieżący plik (wraca na początek kolejki) i wstrzymuje kolejkę."""
        with self._lock:
            self._running = False
            if self._proc and self._current:
                self._abort = "requeue"
                self._kill()

    def remove_job(self, job_id: int) -> None:
        with self._lock:
            if self._current and self._current["job_id"] == job_id and self._proc:
                self._abort = "cancel"
                self._kill()
                return
        job = self.db.get_job(job_id)
        if job and job["status"] != "running":
            self.db.delete_job(job_id)

    def retry_job(self, job_id: int) -> None:
        job = self.db.get_job(job_id)
        if not job or job["status"] in ("queued", "running"):
            return
        self.db.delete_job(job_id)
        self.db.add_jobs([job["file_id"]], job["kind"], force=True)
        self._wake.set()

    def notify_added(self) -> None:
        self._wake.set()

    def _kill(self) -> None:
        # Wynik przerwanego zadania i tak wyrzucamy, więc nie czekamy na łagodne zamknięcie
        # (ffmpeg po SIGTERM potrafi jeszcze długo "domykać" plik).
        try:
            if self._proc and self._proc.poll() is None:
                self._proc.kill()
        except OSError:
            pass

    # ------------------------------------------------------------------ stan dla UI
    def status(self) -> dict[str, Any]:
        with self._lock:
            current = dict(self._current) if self._current else None
            running = self._running
            message = self._message
        stats = self.db.queue_stats()
        speed = stats["avg_speed"]
        if current and current.get("kind") == "encode" and current.get("speed"):
            speed = current["speed"]
        remaining = stats["remaining_duration"]
        eta_total = None
        if speed:
            eta_total = remaining / speed
            if current and current.get("kind") == "encode" and current.get("eta"):
                eta_total += current["eta"]
        enc, ten_bit, warn = self.resolve_encoder()
        return {
            "running": running,
            "current": current,
            "message": message,
            "stats": {**stats, "eta_total": eta_total},
            "settings": self.settings(),
            "effective_encoder": enc,
            "effective_ten_bit": ten_bit,
            "encoder_warning": warn,
            "qualities": {k: {"label": v["label"], "description": v["description"]}
                          for k, v in QUALITY_PRESETS.items()},
        }

    # ------------------------------------------------------------------ worker
    def _loop(self) -> None:
        while True:
            try:
                with self._lock:
                    running = self._running
                job = self.db.next_job(include_encodes=running)
                if job is None:
                    if running and not self.db.next_job(include_encodes=True):
                        with self._lock:
                            self._running = False
                            self._message = {"kind": "ok", "text": "Kolejka zakończona – wszystkie pliki przetworzone."}
                    self._wake.wait(timeout=2)
                    self._wake.clear()
                    continue
                self._run_job(job)
            except Exception:  # worker nie może umrzeć
                log.exception("Błąd w pętli kolejki")
                time.sleep(2)

    def _fail(self, job: dict, error: str, pause: bool = False) -> None:
        self.db.update_job(job["id"], status="failed", error=error, finished_at=time.time())
        if pause:
            with self._lock:
                self._running = False
                self._message = {"kind": "bad", "text": error}

    def _run_job(self, job: dict) -> None:
        f = self.db.file_for_work(job["file_id"])
        if not f or not f["info"] or not f["probe"]:
            return self._fail(job, "Brak danych o pliku – zeskanuj folder ponownie")
        if not os.path.exists(f["path"]):
            return self._fail(job, "Plik źródłowy nie istnieje (przeniesiony lub usunięty?)")
        bins = find_binaries(self.cfg)
        if not bins.ffmpeg:
            return self._fail(job, "Nie znaleziono ffmpeg – sprawdź zakładkę Diagnostyka", pause=True)

        encoder, ten_bit, warn = self.resolve_encoder()
        if not encoder:
            self.db.update_job(job["id"], status="queued")
            with self._lock:
                self._running = False
                self._message = {"kind": "bad", "text": warn or "Brak działającego enkodera"}
            return
        settings = self.settings()
        quality = settings["quality"]
        info = f["info"]
        duration = float(f["duration"] or info.get("duration") or 0)
        if duration <= 0:
            return self._fail(job, "Nieznana długość nagrania")
        target_bpp = analyzer._target_bpp(int(info.get("height") or 1080), self.cfg["analysis"]["target_bpp"])

        is_sample = job["kind"] == "sample"
        sample_range = None
        if is_sample:
            length = min(SAMPLE_SECONDS, duration)
            start = max(0.0, duration / 2 - length / 2)
            sample_range = (start, length)
            self.samples_dir.mkdir(parents=True, exist_ok=True)
            final = self.samples_dir / f"sample_{f['id']}.mkv"
            part = self.samples_dir / f"sample_{f['id']}.part.mkv"
            media_duration = length
        else:
            final = staging_path(f["root"], f["rel_path"])
            part = part_path(final)
            try:
                final.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                return self._fail(job, f"Nie mogę utworzyć folderu {final.parent}: {exc}", pause=True)
            media_duration = duration
            need = int((f.get("size") or 0) * 0.6) + FREE_SPACE_MARGIN
            try:
                free = shutil.disk_usage(final.parent).free
                if free < need:
                    self.db.update_job(job["id"], status="queued")
                    with self._lock:
                        self._running = False
                        self._message = {"kind": "bad", "text": (
                            f"Za mało miejsca na dysku docelowym ({free / 1e9:.1f} GB wolne). "
                            "Kolejka wstrzymana.")}
                    return
            except OSError:
                pass

        try:
            cmd, notes = build_command(bins.ffmpeg, f["path"], str(part), f["probe"], info, encoder,
                                       quality, ten_bit, target_bpp, sample_range)
        except ValueError as exc:
            return self._fail(job, str(exc))

        started = time.time()
        self.db.update_job(job["id"], status="running", started_at=started, encoder=encoder,
                           quality=quality, command=subprocess.list2cmdline(cmd),
                           output_path=str(final), media_duration=media_duration,
                           notes_json=json.dumps(notes), error=None)
        with self._lock:
            self._abort = None
            self._current = {
                "job_id": job["id"], "file_id": f["id"], "kind": job["kind"], "rel_path": f["rel_path"],
                "encoder": encoder, "quality": quality, "ten_bit": ten_bit, "started_at": started,
                "media_duration": media_duration, "source_size": f["size"],
                "progress": 0.0, "fps": None, "speed": None, "eta": None, "out_size": 0, "est_final": None,
                "output_path": str(final),
            }

        stderr_tail: deque[str] = deque(maxlen=80)
        try:
            proc = popen(cmd, low_priority=bool(settings.get("low_priority", True)))
        except OSError as exc:
            with self._lock:
                self._current = None
            return self._fail(job, f"Nie udało się uruchomić ffmpeg: {exc}")
        with self._lock:
            self._proc = proc

        def read_stderr() -> None:
            assert proc.stderr is not None
            for line in proc.stderr:
                line = line.strip()
                if line:
                    stderr_tail.append(line)

        err_thread = threading.Thread(target=read_stderr, daemon=True)
        err_thread.start()

        frames = 0
        block: dict[str, str] = {}
        assert proc.stdout is not None
        for line in proc.stdout:
            key, _, value = line.strip().partition("=")
            if not key:
                continue
            block[key] = value
            if key != "progress":
                continue
            if block.get("frame", "").isdigit():
                frames = int(block["frame"])
            self._update_progress(block, media_duration)
            block = {}
        proc.wait()
        err_thread.join(timeout=5)

        with self._lock:
            abort = self._abort
            self._abort = None
            self._proc = None
            self._current = None

        if abort:
            remove_quietly(part)
            if abort == "requeue":
                self.db.update_job(job["id"], status="queued", started_at=None, progress=None,
                                   fps=None, speed=None)
            else:
                self.db.delete_job(job["id"])
            return

        wall = time.time() - started
        if proc.returncode == 0 and part.exists() and part.stat().st_size > 0:
            try:
                os.replace(part, final)
                if not is_sample:
                    src_mtime = os.stat(f["path"]).st_mtime
                    os.utime(final, (time.time(), src_mtime))
            except OSError as exc:
                remove_quietly(part)
                return self._fail(job, f"Nie udało się zapisać wyniku: {exc}")
            out_size = final.stat().st_size
            self.db.update_job(job["id"], status="done", finished_at=time.time(), progress=1.0,
                               out_size=out_size, speed=media_duration / wall if wall > 0 else None,
                               fps=frames / wall if wall > 0 and frames else None)
            if is_sample:
                est = int(out_size / media_duration * duration)
                self.db.set_sample_result(f["id"], est, frames / wall if wall > 0 and frames else None,
                                          encoder, quality)
                self._extract_original_fragment(bins.ffmpeg, f, sample_range)
            log.info("Zakończono %s: %s → %.1f MB", job["kind"], f["rel_path"], out_size / 1e6)
        else:
            remove_quietly(part)
            lines = [l for l in stderr_tail if not l.startswith("Svt[")]
            error = _explain_error(encoder, "\n".join(lines), proc.returncode)
            # Enkoder nie wystartował w ogóle – kolejne pliki skończyłyby się tak samo.
            encoder_broken = any("Error while opening encoder" in l for l in lines)
            self._fail(job, error, pause=encoder_broken)
            if encoder_broken:
                with self._lock:
                    self._message = {"kind": "bad", "text": (
                        f"Enkoder {encoder} nie uruchomił się – kolejka wstrzymana. "
                        "Wybierz inny enkoder albo uruchom Diagnostykę.")}
            log.warning("Błąd kodowania %s: %s", f["rel_path"], lines[-3:])

    def _update_progress(self, block: dict[str, str], media_duration: float) -> None:
        out_us = block.get("out_time_us") or block.get("out_time_ms")
        try:
            out_time = max(0.0, int(out_us) / 1_000_000) if out_us and out_us != "N/A" else None
        except ValueError:
            out_time = None
        try:
            speed = float(block.get("speed", "").rstrip("x"))
        except ValueError:
            speed = None
        try:
            fps = float(block.get("fps", ""))
        except ValueError:
            fps = None
        try:
            size = int(block.get("total_size", ""))
        except ValueError:
            size = None
        with self._lock:
            cur = self._current
            if not cur:
                return
            if out_time is not None and media_duration > 0:
                cur["progress"] = min(1.0, out_time / media_duration)
            if speed and speed > 0:
                cur["speed"] = speed
            if fps:
                cur["fps"] = fps
            if size:
                cur["out_size"] = size
            p = cur["progress"]
            if cur["speed"] and out_time is not None:
                cur["eta"] = max(0.0, (media_duration - out_time) / cur["speed"])
            # Na początku muxer buforuje dane, więc rzetelny szacunek jest możliwy dopiero później.
            if p and p > 0.1 and cur["out_size"] > 2_000_000:
                cur["est_final"] = int(cur["out_size"] / p)

    def _extract_original_fragment(self, ffmpeg: str, f: dict, sample_range: tuple[float, float] | None) -> None:
        """Ten sam fragment oryginału (bez kodowania) – do porównania jakości z próbką."""
        if not sample_range:
            return
        out = self.samples_dir / f"sample_{f['id']}_oryginal.mkv"
        try:
            run([ffmpeg, "-hide_banner", "-nostdin", "-y", "-v", "error",
                 "-ss", f"{sample_range[0]:.3f}", "-t", f"{sample_range[1]:.3f}", "-i", f["path"],
                 "-map", "0:v:0", "-map", "0:a?", "-c", "copy", "-f", "matroska", str(out)], timeout=300)
        except (OSError, subprocess.SubprocessError):
            remove_quietly(out)

