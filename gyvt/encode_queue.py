"""Kolejka kodowania: jeden worker w tle, który przetwarza pliki po kolei.

Przebieg kodowania jednego pliku:
1. kodowanie do  <folder docelowy>/<podfoldery>/klip.gyvt-part.mp4
2. weryfikacja tego pliku (długość, ścieżki, dekodowanie – patrz verify.py)
3. dopiero po udanej weryfikacji zmiana nazwy na klip.mp4

Dzięki temu w folderze docelowym plik pod "normalną" nazwą = plik sprawdzony.
Nieudana weryfikacja → plik roboczy jest kasowany, zadanie ma status błędu z powodem.

- Próbki (20 s ze środka nagrania) mają pierwszeństwo i działają też przy wstrzymanej kolejce.
- Zadania "verify" sprawdzają wyniki zakodowane wcześniej (np. w v0.2, bez weryfikacji).
- Zadania "copy" kopiują do folderu docelowego oryginał bez zmian (pliki, których nie warto kompresować),
  a "move" przenoszą zweryfikowane wyniki z _gyvt_staging (v0.2) – tak powstaje kompletne archiwum.
- Po restarcie aplikacji przerwane zadanie wraca do kolejki, a kolejka czeka na "Start".
"""

from __future__ import annotations

import json
import re
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import analyzer, verify, visual
from .db import Database
from .diagnostics import VIDEO_DECODER_ERR, Diagnostics, _explain_error, encoder_works
from .encoding import (CONTAINERS, NAME_SUFFIX_PRESETS, QUALITY_PRESETS, STAGING_DIR_NAME, SUPPORTED_ENCODERS,
                       PARAMSET_ERR_RE, RECONFIG_RE, audio_repair_command, build_command, choose_container,
                       param_set_types,
                       size_for_changing_resolution, clean_suffix, is_inside, output_path, part_path, remove_quietly, resolve_output_dir,
                       same_file)
from .ffmpeg import ProbeError, find_binaries, popen, probe, run
from .filetimes import copy_times, iso_utc, source_times

log = logging.getLogger("gyvt.queue")

SAMPLE_SECONDS = 20.0
FREE_SPACE_MARGIN = 512 * 1024 * 1024  # zapas na dysku docelowym ponad szacowany rozmiar

MAX_PARALLEL = 3
CPU_SLOT_INDEX = 9  # stanowisko „dodatkowe kodowanie na procesorze”
CPU_ENCODER = "libsvtav1"
DEFAULT_SETTINGS = {"encoder": "auto", "quality": "balanced", "low_priority": True, "cpu_extra": False, "all_cores": True,
                    "container": "mp4", "verify_mode": "full", "parallel": "auto", "after_queue": "none",
                    "name_suffix": ""}

AFTER_QUEUE = {
    "none": "Nic nie rób",
    "sleep": "Uśpij komputer",
    "hibernate": "Hibernuj komputer",
    "shutdown": "Wyłącz komputer",
}
POWER_DELAY = 60  # sekund na anulowanie przed uśpieniem/wyłączeniem


DAMAGED_VIDEO_MIN = 10  # od tylu błędów odczytu klatek oryginał uznajemy za uszkodzony (notatka w UI)
AUDIO_INHERITED_PREFIX = "Oryginał ma uszkodzone fragmenty dźwięku"
# Wynik większy niż ten ułamek oryginału nie jest wart zachowania (traci jakość, a miejsca prawie nie oszczędza):
# zamiast niego do archiwum trafia kopia oryginału bez zmian.
NO_GAIN_RATIO = 0.9
VISUAL_FAIL_PREFIX = "Obraz po kompresji nie zgadzał się z oryginałem"
TOO_SMALL_RE = re.compile(r"Frame dimensions are less than the minimum", re.I)
NO_GAIN_PREFIX = "Kompresja nic nie dała"


def _mb(n: float) -> str:
    return f"{n / 1e6:,.0f} MB".replace(",", " ")


@dataclass
class RunResult:
    returncode: int | None = None
    frames: int = 0
    lines: list[str] = field(default_factory=list)
    aborted: str | None = None  # None | "requeue" | "cancel"
    video_decode_errors: int = 0  # błędy odczytu klatek oryginału (uszkodzone źródło)
    reconfig: list[str] = field(default_factory=list)  # zmiany rozdzielczości/formatu w trakcie nagrania
    fake_headers: int = 0  # „nagłówki strumienia” z losowych bajtów (sps_id out of range, non-existing PPS…)


@dataclass
class Slot:
    """Jedno "stanowisko" kolejki: własny proces ffmpeg, własne bieżące zadanie i postęp."""
    index: int
    current: dict[str, Any] | None = None
    proc: subprocess.Popen | None = None
    abort: str | None = None  # None | "requeue" | "cancel"
    event: threading.Event = field(default_factory=threading.Event)  # "jest nowa praca"
    cpu: bool = False  # dodatkowe stanowisko na procesorze (SVT-AV1) obok enkodera karty


class EncodeQueue:
    def __init__(self, db: Database, cfg: dict, diagnostics: Diagnostics, samples_dir: Path):
        self.db = db
        self.cfg = cfg
        self.diagnostics = diagnostics
        self.samples_dir = samples_dir
        self._lock = threading.Lock()
        self._running = False
        self._focus: int | None = None  # kolejka „tylko ten udział” (None = wszystkie)
        self._message: dict[str, str] | None = None
        self._power: dict[str, Any] | None = None  # zaplanowane uśpienie/wyłączenie
        # (czas, id pliku) – UI dociąga tylko pliki, które się zmieniły, zamiast całej listy.
        self._changes: deque[tuple[float, int]] = deque(maxlen=5000)
        self._tls = threading.local()
        self._slots = [Slot(i) for i in range(MAX_PARALLEL)] + [Slot(CPU_SLOT_INDEX, cpu=True)]
        self.on_encode_done = None  # wywoływane po każdym udanym kodowaniu (kalibracja szacunków)

        for job in db.reset_interrupted():
            if job.get("output_path") and job["kind"] != "verify":
                remove_quietly(part_path(Path(job["output_path"])))  # kodowanie i kopia piszą do *.gyvt-part
        for slot in self._slots:
            threading.Thread(target=self._loop, args=(slot,), name=f"encode-queue-{slot.index}",
                             daemon=True).start()
        threading.Thread(target=self._power_loop, name="power", daemon=True).start()

    # Kod workera odwołuje się do self._current / _proc / _abort – to zawsze dane slotu
    # bieżącego wątku (każdy wątek kolejki ma swój slot).
    @property
    def _slot(self) -> Slot:
        return self._tls.slot

    @property
    def _current(self) -> dict[str, Any] | None:
        return self._tls.slot.current

    @_current.setter
    def _current(self, value: dict[str, Any] | None) -> None:
        self._tls.slot.current = value

    @property
    def _proc(self) -> subprocess.Popen | None:
        return self._tls.slot.proc

    @_proc.setter
    def _proc(self, value: subprocess.Popen | None) -> None:
        self._tls.slot.proc = value

    @property
    def _abort(self) -> str | None:
        return self._tls.slot.abort

    @_abort.setter
    def _abort(self, value: str | None) -> None:
        self._tls.slot.abort = value

    def parallel(self) -> int:
        """Ile plików kodować naraz. 'auto': 2 dla NVENC (RTX 40 ma dwa enkodery), 1 dla reszty –
        SVT-AV1 i tak zajmuje wszystkie rdzenie procesora."""
        value = self.settings()["parallel"]
        if value == "auto":
            enc = self.resolve_encoder()[0] or ""
            return 2 if enc.endswith("_nvenc") else 1
        try:
            return max(1, min(MAX_PARALLEL, int(value)))
        except (TypeError, ValueError):
            return 1

    # ------------------------------------------------------------------ zmiany dla UI
    def mark_changed(self, *file_ids: int) -> None:
        now = time.time()
        with self._lock:
            for fid in file_ids:
                self._changes.append((now, fid))

    def changes_since(self, since: float) -> list[int] | None:
        """Id plików zmienionych od `since`. None = zmian za dużo, odśwież całą listę."""
        with self._lock:
            if self._changes and len(self._changes) == self._changes.maxlen and self._changes[0][0] > since:
                return None
            ids = {fid for ts, fid in self._changes if ts > since}
        return None if len(ids) > 300 else sorted(ids)

    # ------------------------------------------------------------------ ustawienia
    def settings(self) -> dict[str, Any]:
        s = {**DEFAULT_SETTINGS, **self.db.get_settings()}
        if s["quality"] not in QUALITY_PRESETS:
            s["quality"] = "balanced"
        if s["container"] not in CONTAINERS:
            s["container"] = "mp4"
        if s["verify_mode"] not in verify.VERIFY_MODES:
            s["verify_mode"] = "full"
        return s

    def update_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        clean: dict[str, Any] = {}
        if "encoder" in values:
            if values["encoder"] != "auto" and values["encoder"] not in SUPPORTED_ENCODERS:
                raise ValueError("Nieznany enkoder")
            clean["encoder"] = values["encoder"]
        for key, allowed, msg in (("quality", QUALITY_PRESETS, "Nieznany poziom jakości"),
                                  ("container", CONTAINERS, "Nieznany format pliku"),
                                  ("verify_mode", verify.VERIFY_MODES, "Nieznany tryb weryfikacji")):
            if key in values:
                if values[key] not in allowed:
                    raise ValueError(msg)
                clean[key] = values[key]
        if "low_priority" in values:
            clean["low_priority"] = bool(values["low_priority"])
        if "cpu_extra" in values:
            clean["cpu_extra"] = bool(values["cpu_extra"])
        if "all_cores" in values:
            clean["all_cores"] = bool(values["all_cores"])
        if "parallel" in values:
            if str(values["parallel"]) not in ("auto", *[str(i) for i in range(1, MAX_PARALLEL + 1)]):
                raise ValueError("Nieprawidłowa liczba równoległych kodowań")
            clean["parallel"] = values["parallel"] if values["parallel"] == "auto" else int(values["parallel"])
        if "name_suffix" in values:
            clean["name_suffix"] = clean_suffix(values["name_suffix"])
        if "after_queue" in values:
            if values["after_queue"] not in AFTER_QUEUE:
                raise ValueError("Nieznana akcja po zakończeniu kolejki")
            clean["after_queue"] = values["after_queue"]
        self.db.set_settings(clean)
        self._wake_all()
        return self.settings()

    def _diag(self) -> dict:
        return (self.diagnostics.status() or {}).get("result") or {}

    def resolve_encoder(self) -> tuple[str | None, bool, str | None]:
        """(enkoder, 10-bit, ostrzeżenie). 'auto' = polecany z diagnostyki, a bez niej SVT-AV1."""
        chosen = self.settings()["encoder"]
        result = self._diag()
        diag = {e["name"]: e for e in result.get("encoders", [])}
        if chosen == "auto":
            chosen = result.get("recommended") or "libsvtav1"
        entry = diag.get(chosen)
        if entry is not None and not entry.get("works"):
            return None, False, f"Enkoder {chosen} nie działa na tym komputerze (zakładka Diagnostyka)"
        ten_bit = entry.get("ten_bit", True) if entry else True
        return chosen, ten_bit, None

    def cpu_extra_state(self) -> tuple[bool, str | None]:
        """(czy stanowisko procesora działa, powód jeśli nie). Ma sens tylko obok enkodera karty."""
        enc = self.resolve_encoder()[0] or ""
        if not enc or enc == CPU_ENCODER:
            return False, "Kodowanie i tak idzie na procesorze (SVT-AV1) – dodatkowe stanowisko nic nie da."
        entry = {e["name"]: e for e in self._diag().get("encoders", [])}.get(CPU_ENCODER)
        if entry is not None and not entry.get("works"):
            return False, "SVT-AV1 nie działa na tym komputerze (zakładka Diagnostyka)."
        return True, None

    def cpu_extra_active(self) -> bool:
        return bool(self.settings().get("cpu_extra")) and self.cpu_extra_state()[0]

    # ------------------------------------------------------------------ sterowanie
    def start(self, root_id: int | None = None) -> None:
        """root_id = koduj tylko ten udział (reszta kolejki czeka); None = wszystkie udziały po kolei.
        Zadania innego udziału, które już się kodują, zostają dokończone."""
        with self._lock:
            self._running = True
            self._focus = root_id
            self._message = None
        self._wake_all()

    def pause(self) -> None:
        with self._lock:
            self._running = False

    def stop_current(self) -> None:
        """Przerywa bieżące pliki (wracają na początek kolejki) i wstrzymuje kolejkę."""
        with self._lock:
            self._running = False
            for slot in self._slots:
                if slot.current:
                    slot.abort = "requeue"
                    self._kill_slot(slot)

    def remove_job(self, job_id: int) -> None:
        with self._lock:
            for slot in self._slots:
                if slot.current and slot.current["job_id"] == job_id:
                    slot.abort = "cancel"
                    self._kill_slot(slot)
                    return
        job = self.db.get_job(job_id)
        if job and job["status"] != "running":
            self.db.delete_job(job_id)
            self.mark_changed(job["file_id"])

    def retry_job(self, job_id: int) -> None:
        job = self.db.get_job(job_id)
        if not job or job["status"] in ("queued", "running"):
            return
        self.db.delete_job(job_id)
        self.db.add_jobs([job["file_id"]], job["kind"], force=True)
        self.mark_changed(job["file_id"])
        self._wake_all()

    def retry_failed(self) -> int:
        """Ponawia wszystkie nieudane kodowania (ostatnie zadanie każdego pliku)."""
        with self.db._lock:
            # pomijamy pliki, których oryginał już skopiowano do archiwum bez zmian (albo właśnie się kopiuje)
            rows = self.db._conn.execute(
                """SELECT j.id FROM jobs j WHERE j.kind = 'encode' AND j.status = 'failed'
                   AND j.id = (SELECT MAX(id) FROM jobs WHERE file_id = j.file_id AND kind = 'encode')
                   AND NOT EXISTS (SELECT 1 FROM jobs c WHERE c.file_id = j.file_id AND c.kind = 'copy'
                                   AND c.status IN ('done','queued','running'))""").fetchall()
        for (job_id,) in rows:
            self.retry_job(job_id)
        return len(rows)

    def notify_added(self, file_ids: list[int]) -> None:
        with self._lock:  # „Kolejka/udział zakończony” jest już nieaktualne
            if self._message and self._message.get("kind") == "ok":
                self._message = None
        self.mark_changed(*file_ids)
        self._wake_all()

    def _wake_all(self) -> None:
        for slot in self._slots:
            slot.event.set()

    def _kill(self) -> None:
        self._kill_slot(self._slot)

    @staticmethod
    def _kill_slot(slot: Slot) -> None:
        # Wynik przerwanego zadania i tak wyrzucamy, więc nie czekamy na łagodne zamknięcie.
        try:
            if slot.proc and slot.proc.poll() is None:
                slot.proc.kill()
        except OSError:
            pass

    # ------------------------------------------------------------------ stan dla UI
    def status(self) -> dict[str, Any]:
        with self._lock:
            currents = [dict(s.current) for s in self._slots if s.current]
            running = self._running
            message = self._message
            power = dict(self._power) if self._power else None
        parallel = self.parallel()
        stats = self.db.queue_stats()
        encoding = [c for c in currents if c.get("kind") == "encode"]
        speed = stats["avg_speed"]  # sekundy nagrania na sekundę pracy, na jedno stanowisko
        if not speed and encoding and encoding[0].get("speed"):
            speed = encoding[0]["speed"]
        eta_total = None
        if speed:
            eta_total = stats["remaining_duration"] / (speed * parallel)
            etas = [c["eta"] for c in encoding if c.get("eta")]
            if etas:
                eta_total += max(etas)
        enc, ten_bit, warn = self.resolve_encoder()
        cpu_ok, cpu_reason = self.cpu_extra_state()
        if power:
            power["seconds_left"] = max(0, int(power["at"] - time.time()))
            power["label"] = AFTER_QUEUE.get(power["action"], power["action"])
        return {
            "running": running,
            "focus_root": self._focus,
            "cpu_extra_available": cpu_ok,
            "cpu_extra_reason": cpu_reason,
            "cpu_extra_active": bool(self.settings().get("cpu_extra")) and cpu_ok,
            "current": currents[0] if currents else None,
            "currents": currents,
            "parallel": parallel,
            "power": power,
            "after_queue_options": AFTER_QUEUE,
            "name_suffix_presets": NAME_SUFFIX_PRESETS,
            "message": message,
            "stats": {**stats, "eta_total": eta_total},
            "settings": self.settings(),
            "effective_encoder": enc,
            "effective_ten_bit": ten_bit,
            "encoder_warning": warn,
            "qualities": {k: {"label": v["label"], "description": v["description"]}
                          for k, v in QUALITY_PRESETS.items()},
            "containers": CONTAINERS,
            "verify_modes": verify.VERIFY_MODES,
            "now": time.time(),
            "platform": sys.platform,
        }

    # ------------------------------------------------------------------ worker
    def _loop(self, slot: Slot) -> None:
        self._tls.slot = slot
        while True:
            try:
                with self._lock:
                    running = self._running
                # Stanowiska powyżej ustawionej liczby równoległych kodowań czekają.
                # Pierwsze stanowisko obsługuje też próbki, gdy kolejka jest wstrzymana.
                if slot.cpu:
                    idle = not running or not self.cpu_extra_active()
                else:
                    idle = slot.index >= self.parallel() or (slot.index > 0 and not running)
                if idle:
                    slot.event.wait(timeout=2)
                    slot.event.clear()
                    continue
                if slot.cpu:  # procesor bierze tylko kodowania – próbki/kopie/weryfikacje zostają dla reszty
                    job = self.db.claim_next_job(include_encodes=True, root_id=self._focus,
                                                 kinds=("encode",), with_samples=False)
                else:
                    job = self.db.claim_next_job(include_encodes=running, root_id=self._focus)
                if job is None:
                    self._check_finished()
                    slot.event.wait(timeout=2)
                    slot.event.clear()
                    continue
                self._wake_all()  # obudź pozostałe stanowiska – może jest więcej pracy
                try:
                    self._run_job(job)
                finally:
                    with self._lock:
                        slot.current = None
                        slot.proc = None
                        slot.abort = None
                    self.mark_changed(job["file_id"])
                    self._check_finished()
            except Exception:  # worker nie może umrzeć
                log.exception("Błąd w pętli kolejki")
                time.sleep(2)

    def _check_finished(self) -> None:
        """Kolejka skończona = uruchomiona, nic nie czeka i żadne stanowisko nie pracuje."""
        with self._lock:
            if not self._running or any(s.current for s in self._slots):
                return
        focus = self._focus
        if self.db.next_job(include_encodes=True, root_id=focus):
            return
        with self._lock:
            if not self._running or any(s.current for s in self._slots):
                return
            self._running = False
            if focus is None:
                self._message = {"kind": "ok", "text": "Kolejka zakończona – wszystkie pliki przetworzone."}
            else:
                root = self.db.get_root(focus) or {}
                left = self.db.next_job(include_encodes=True) is not None
                self._message = {"kind": "ok", "text": f"Udział {root.get('path', '')} zakończony – wszystkie jego pliki "
                                 "przetworzone." + (" Zadania innych udziałów czekają w kolejce." if left else "")}
        self._schedule_power_action()

    # ------------------------------------------------------------------ po zakończeniu kolejki
    def _schedule_power_action(self) -> None:
        action = self.settings().get("after_queue", "none")
        if action == "none":
            return
        # Jednorazowo: po wykonaniu wraca do "Nic nie rób", żeby jutro nie wyłączyło się przypadkiem.
        self.db.set_settings({"after_queue": "none"})
        with self._lock:
            self._power = {"action": action, "at": time.time() + POWER_DELAY}
        log.info("Zaplanowano %s za %d s", action, POWER_DELAY)

    def cancel_power_action(self) -> None:
        with self._lock:
            self._power = None

    def _power_loop(self) -> None:
        while True:
            time.sleep(1)
            with self._lock:
                power = self._power
                due = power and time.time() >= power["at"]
                if due:
                    self._power = None
            if due:
                self._execute_power(power["action"])

    @staticmethod
    def _execute_power(action: str) -> None:
        if sys.platform != "win32":
            log.warning("Akcja %s działa tylko na Windows – pomijam", action)
            return
        commands = {
            "sleep": ["powershell", "-NoProfile", "-Command",
                      "Add-Type -AssemblyName System.Windows.Forms;"
                      "[System.Windows.Forms.Application]::SetSuspendState('Suspend', $false, $false)"],
            "hibernate": ["shutdown", "/h"],
            "shutdown": ["shutdown", "/s", "/t", "0"],
        }
        cmd = commands.get(action)
        if cmd:
            log.info("Wykonuję: %s", action)
            try:
                run(cmd, timeout=60)
            except (OSError, subprocess.SubprocessError) as exc:
                log.error("Nie udało się wykonać %s: %s", action, exc)

    def _fail(self, job: dict, error: str, pause: bool = False, **extra: Any) -> None:
        self.db.update_job(job["id"], status="failed", error=error, finished_at=time.time(), **extra)
        if pause:
            with self._lock:
                self._running = False
                self._message = {"kind": "bad", "text": error}

    def _pause_with(self, job: dict, text: str) -> None:
        """Zadanie wraca do kolejki, a kolejka staje – np. brak miejsca albo zły enkoder."""
        self.db.update_job(job["id"], status="queued", started_at=None)
        with self._lock:
            self._running = False
            self._message = {"kind": "bad", "text": text}

    def _handle_abort(self, job: dict, abort: str, part: Path | None) -> None:
        if part is not None:
            remove_quietly(part)
        if abort == "requeue":
            self.db.update_job(job["id"], status="queued", started_at=None, progress=None, fps=None, speed=None)
        else:
            self.db.delete_job(job["id"])

    def _run_job(self, job: dict) -> None:
        f = self.db.file_for_work(job["file_id"])
        if f and job["kind"] in ("copy", "move"):
            # Kopia bez zmian nie potrzebuje ffmpeg ani danych z ffprobe (działa też dla nieczytelnych plików).
            return self._archive_transfer(job, f)
        if not f or not f["info"] or not f["probe"]:
            return self._fail(job, "Brak danych o pliku – zeskanuj folder ponownie")
        bins = find_binaries(self.cfg)
        if not bins.ffmpeg or not bins.ffprobe:
            return self._fail(job, "Nie znaleziono ffmpeg/ffprobe – sprawdź zakładkę Diagnostyka", pause=True)
        if job["kind"] == "verify":
            return self._verify_existing(job, f, bins)
        if not os.path.exists(f["path"]):
            return self._fail(job, "Plik źródłowy nie istnieje (przeniesiony lub usunięty?)")
        return self._encode(job, f, bins)

    # ------------------------------------------------------------------ uruchamianie ffmpeg
    def _run_ffmpeg(self, cmd: list[str], media_duration: float, low_priority: bool,
                    progress_base: float = 0.0, progress_span: float = 1.0) -> RunResult:
        """Uruchamia ffmpeg z -progress pipe:1 i aktualizuje postęp bieżącego zadania.
        progress_base/span pozwalają złożyć postęp z kilku uruchomień (np. 3 fragmenty)."""
        res = RunResult()
        tail: deque[str] = deque(maxlen=80)
        try:
            proc = popen(cmd, low_priority=low_priority, all_cores=bool(self.settings().get("all_cores")))
        except OSError as exc:
            res.returncode = -1
            res.lines = [f"Nie udało się uruchomić ffmpeg: {exc}"]
            return res
        with self._lock:
            self._proc = proc
            if self._abort:  # przerwanie przyszło między uruchomieniami
                self._kill()

        def read_stderr() -> None:
            assert proc.stderr is not None
            for line in proc.stderr:
                line = line.strip()
                if line:
                    tail.append(line)
                    if VIDEO_DECODER_ERR.match(line):
                        res.video_decode_errors += 1
                        if PARAMSET_ERR_RE.search(line):
                            res.fake_headers += 1
                    elif RECONFIG_RE.search(line) and len(res.reconfig) < 50:
                        res.reconfig.append(line)

        err_thread = threading.Thread(target=read_stderr, daemon=True)
        err_thread.start()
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
                res.frames = int(block["frame"])
            self._update_progress(block, media_duration, progress_base, progress_span)
            block = {}
        proc.wait()
        err_thread.join(timeout=5)
        with self._lock:
            res.aborted = self._abort
            self._proc = None
        res.returncode = proc.returncode
        res.lines = list(tail)
        return res

    def _set_phase(self, phase: str) -> None:
        with self._lock:
            if self._current:
                self._current.update(phase=phase, progress=0.0, fps=None, speed=None, eta=None)

    # ------------------------------------------------------------------ weryfikacja
    def _verify_file(self, bins: Any, path: Path, src_probe: dict, codec: str, mode: str,
                     low_priority: bool, src_path: str | None = None,
                     sample_length: float | None = None) -> tuple[list[str], str | None, list[str]]:
        """Zwraca (problemy, przerwanie, uwagi)."""
        notes: list[str] = []
        self._set_phase("verify")
        try:
            out_probe = probe(bins.ffprobe, str(path))
        except ProbeError as exc:
            return [f"Nie da się odczytać wyniku: {exc}"], None, notes
        problems = verify.check_structure(out_probe, src_probe, codec, sample_length)
        if problems:
            return problems, None, notes
        try:
            duration = float(out_probe["format"]["duration"])
        except (KeyError, TypeError, ValueError):
            duration = 0.0
        commands = verify.decode_commands(bins.ffmpeg, str(path), mode, duration)
        total = sum(seconds for _, seconds in commands) or 1.0
        done = 0.0
        audio_errors: list[str] = []
        for cmd, seconds in commands:
            r = self._run_ffmpeg(cmd, seconds, low_priority, done / total, seconds / total)
            if r.aborted:
                return [], r.aborted, notes
            audio, other = verify.split_decode_errors(r.lines)
            if other:
                return [verify.summarize_decode_errors(other)], None, notes
            if r.returncode != 0 and not audio:
                return [f"Dekodowanie zakończone kodem {r.returncode}"], None, notes
            audio_errors += audio
            done += seconds

        if audio_errors:
            # Audio kopiujemy bez zmian – jeśli oryginał ma te same uszkodzone fragmenty dźwięku,
            # to nie nasza wina i wynik nie jest gorszy od oryginału.
            if not src_path or not os.path.exists(src_path):
                return [verify.summarize_decode_errors(audio_errors)], None, notes
            self._set_phase("verify-source")
            r = self._run_ffmpeg(verify.source_audio_command(bins.ffmpeg, src_path),
                                 float(src_probe.get("format", {}).get("duration") or duration or 1), low_priority)
            if r.aborted:
                return [], r.aborted, notes
            src_audio, _ = verify.split_decode_errors(r.lines)
            src_count = len(src_audio)
            if src_count == 0 or (mode != "quick" and len(audio_errors) > src_count * 1.5 + 5):
                msg = verify.summarize_decode_errors(audio_errors)
                return [f"{msg} – w oryginale tych błędów audio {'nie ma' if not src_count else 'jest mniej'}"], None, notes
            notes.append(f"Oryginał ma uszkodzone fragmenty dźwięku ({src_count} błędów dekodowania AAC) – "
                         "audio skopiowane bez zmian, tak samo jak w oryginale. Wideo bez błędów.")
        return [], None, notes

    def _repair_audio(self, bins: Any, part: Path, f: dict, container: str, encoder: str,
                      settings: dict, low_priority: bool) -> tuple[bool, str | None, list[str]]:
        """Dźwięk z oryginału przekodowany do AAC (obraz bez zmian). Zwraca (udało się, przerwanie, uwagi).
        Jeśli się nie uda – zostaje wersja z dźwiękiem skopiowanym 1:1 (jak w oryginale)."""
        fixed_part = part.with_name(part.stem + ".audio" + part.suffix)  # nadal zawiera .gyvt-part
        self._set_phase("audio-repair")
        cmd = audio_repair_command(bins.ffmpeg, str(part), f["path"], str(fixed_part), f["probe"], container)
        r = self._run_ffmpeg(cmd, float(f["duration"] or 1), low_priority)
        if r.aborted:
            remove_quietly(fixed_part)
            return False, r.aborted, []
        if r.returncode != 0 or not fixed_part.exists() or fixed_part.stat().st_size == 0:
            remove_quietly(fixed_part)
            reason = _explain_error("aac", "\n".join(r.lines), r.returncode or -1)
            return False, None, [f"Naprawa dźwięku nie powiodła się ({reason[:120]}) – dźwięk zostaje skopiowany 1:1."]
        # bez porównania z oryginałem: po przekodowaniu dźwięk ma być całkowicie czysty
        problems, abort, _ = self._verify_file(bins, fixed_part, f["probe"], verify.expected_codec(encoder),
                                               settings["verify_mode"], low_priority, src_path=None)
        if abort:
            remove_quietly(fixed_part)
            return False, abort, []
        if problems:
            remove_quietly(fixed_part)
            return False, None, [f"Naprawa dźwięku nie przeszła weryfikacji ({'; '.join(problems)[:120]}) – "
                                 "dźwięk zostaje skopiowany 1:1."]
        try:
            os.replace(fixed_part, part)
        except OSError as exc:
            remove_quietly(fixed_part)
            return False, None, [f"Naprawa dźwięku nie powiodła się ({exc}) – dźwięk zostaje skopiowany 1:1."]
        return True, None, ["Oryginał ma uszkodzony dźwięk – przekodowano go do AAC, w wyniku dźwięk jest bez błędów."]

    def _verify_existing(self, job: dict, f: dict, bins: Any) -> None:
        """Weryfikacja wyniku zakodowanego wcześniej (np. w v0.2 bez weryfikacji)."""
        target = self.db.get_job(job["target_job_id"]) if job.get("target_job_id") else None
        if not target or target["status"] != "done" or not target.get("output_path"):
            return self._fail(job, "Nie ma czego weryfikować – brak udanego kodowania")
        out = Path(target["output_path"])
        if not out.exists():
            self.db.update_job(target["id"], verify_status="failed", verify_error="Plik wyniku nie istnieje")
            return self._fail(job, f"Plik wyniku nie istnieje: {out}")
        settings = self.settings()
        started = time.time()
        self.db.update_job(job["id"], status="running", started_at=started, output_path=str(out),
                           encoder=target["encoder"], media_duration=f["duration"], error=None)
        with self._lock:
            self._abort = None
            self._current = self._current_info(job, f, target["encoder"] or "", target.get("quality") or "",
                                               float(f["duration"] or 0), str(out), phase="verify")
        problems, abort, vnotes = self._verify_file(bins, out, f["probe"], verify.expected_codec(target["encoder"] or ""),
                                                    settings["verify_mode"], bool(settings["low_priority"]),
                                                    src_path=f["path"])
        if abort:
            return self._handle_abort(job, abort, None)
        now = time.time()
        if problems:
            msg = "; ".join(problems)
            self.db.update_job(target["id"], verify_status="failed", verify_error=msg, verified_at=now)
            return self._fail(job, "Weryfikacja nieudana: " + msg, verify_status="failed")
        target_notes = json.loads(target.get("notes_json") or "[]") + vnotes
        self.db.update_job(target["id"], verify_status="passed", verify_error=None, verified_at=now,
                           notes_json=json.dumps(target_notes))
        self.db.update_job(job["id"], status="done", finished_at=now, progress=1.0, verify_status="passed",
                           verified_at=now)

    # ------------------------------------------------------------------ kodowanie
    def _current_info(self, job: dict, f: dict, encoder: str, quality: str, media_duration: float,
                      output: str, phase: str) -> dict[str, Any]:
        return {
            "job_id": job["id"], "file_id": f["id"], "root_id": f.get("root_id"), "kind": job["kind"],
            "rel_path": f["rel_path"],
            "encoder": encoder, "quality": quality, "started_at": time.time(), "phase": phase,
            "media_duration": media_duration, "source_size": f["size"],
            "progress": 0.0, "fps": None, "speed": None, "eta": None, "out_size": 0, "est_final": None,
            "output_path": output,
        }

    def _encode(self, job: dict, f: dict, bins: Any) -> None:
        if self._slot.cpu:
            encoder, ten_bit, warn = CPU_ENCODER, True, None
        else:
            encoder, ten_bit, warn = self.resolve_encoder()
        if not encoder:
            return self._pause_with(job, warn or "Brak działającego enkodera")
        settings = self.settings()
        quality = settings["quality"]
        low_priority = bool(settings["low_priority"])
        info = f["info"]
        duration = float(f["duration"] or info.get("duration") or 0)
        if duration <= 0:
            return self._fail(job, "Nieznana długość nagrania")
        target_bpp = analyzer._target_bpp(int(info.get("height") or 1080), self.cfg["analysis"]["target_bpp"])
        container, container_note = choose_container(f["probe"], f["path"], settings["container"])

        is_sample = job["kind"] == "sample"
        sample_range = None
        if is_sample:
            length = min(SAMPLE_SECONDS, duration)
            sample_range = (max(0.0, duration / 2 - length / 2), length)
            self.samples_dir.mkdir(parents=True, exist_ok=True)
            for old in self.samples_dir.glob(f"sample_{f['id']}.*"):
                remove_quietly(old)
            final = self.samples_dir / f"sample_{f['id']}.{container}"
            media_duration = length
        else:
            out_dir = resolve_output_dir(f["root"], f.get("output_dir"))
            final = output_path(out_dir, f["root"], f["rel_path"], container, settings.get("name_suffix") or "")
            media_duration = duration
        part = part_path(final)

        if not is_sample:
            # Twarde zabezpieczenie: wynik nigdy nie może trafić w miejsce oryginału.
            if same_file(final, f["path"]) or same_file(part, f["path"]):
                return self._fail(job, "Folder docelowy wskazuje na oryginał – zmień folder docelowy", pause=True)
            try:
                final.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                return self._fail(job, f"Nie mogę utworzyć folderu {final.parent}: {exc}", pause=True)
            need = int((f.get("size") or 0) * 0.6) + FREE_SPACE_MARGIN
            try:
                free = shutil.disk_usage(final.parent).free
                if free < need:
                    return self._pause_with(job, f"Za mało miejsca na dysku docelowym ({free / 1e9:.1f} GB wolne). "
                                                 "Kolejka wstrzymana.")
            except OSError:
                pass

        try:
            cmd, notes = build_command(bins.ffmpeg, f["path"], str(part), f["probe"], info, encoder, quality,
                                       ten_bit, target_bpp, container, sample_range,
                                       creation_time=iso_utc(source_times(f["path"])[0]))
        except ValueError as exc:
            return self._fail(job, str(exc))
        if container_note:
            notes.insert(0, container_note)

        started = time.time()
        self.db.update_job(job["id"], status="running", started_at=started, encoder=encoder, quality=quality,
                           command=subprocess.list2cmdline(cmd), output_path=str(final), container=container,
                           media_duration=media_duration, notes_json=json.dumps(notes), error=None,
                           verify_status=None, verify_error=None)
        with self._lock:
            self._abort = None
            self._current = self._current_info(job, f, encoder, quality, media_duration, str(final), "encode")
            self._current["ten_bit"] = ten_bit
        self.mark_changed(f["id"])

        fixed = None
        r = self._run_ffmpeg(cmd, media_duration, low_priority)
        if r.aborted:
            return self._handle_abort(job, r.aborted, part)
        failed = r.returncode != 0 or not part.exists() or part.stat().st_size == 0
        too_small = failed and any(TOO_SMALL_RE.search(l) for l in r.lines)
        header_ok = min(int(info.get("width") or 0), int(info.get("height") or 0)) >= 144
        if failed and (r.reconfig or (too_small and header_ok)):
            # Rozdzielczość zmienia się w trakcie nagrania (np. gra w oknie) – enkoder karty tego nie obsłuży.
            # Druga próba w stałym rozmiarze (największym, jaki wystąpił).
            remove_quietly(part)
            size, seen = size_for_changing_resolution(info, r.reconfig)
            fixed = size
            try:
                cmd, notes2 = build_command(bins.ffmpeg, f["path"], str(part), f["probe"], info, encoder, quality,
                                            ten_bit, target_bpp, container, sample_range,
                                            creation_time=iso_utc(source_times(f["path"])[0]), fixed_size=size)
            except ValueError as exc:
                return self._fail(job, str(exc))
            what = (f"Rozdzielczość zmieniała się w trakcie nagrania ({', '.join(seen[:4])})" if len(seen) > 1
                    else "Uszkodzone klatki o nieprawidłowym rozmiarze" if too_small and not r.reconfig
                    else "Parametry obrazu zmieniały się w trakcie nagrania (uszkodzone klatki)")
            notes = ([container_note] if container_note else []) + notes2 + [
                f"{what} – zakodowano w stałym rozmiarze {size[0]}×{size[1]}: fragmenty o innym rozmiarze "
                "przeskalowane z zachowaniem proporcji (ew. czarne pasy)."]
            self.db.update_job(job["id"], command=subprocess.list2cmdline(cmd), notes_json=json.dumps(notes))
            with self._lock:
                if self._current:
                    self._current.update(progress=0.0, out_size=0, eta=None)
            r = self._run_ffmpeg(cmd, media_duration, low_priority)
            if r.aborted:
                return self._handle_abort(job, r.aborted, part)
        encode_wall = time.time() - started

        if r.returncode != 0 or not part.exists() or part.stat().st_size == 0:
            remove_quietly(part)
            lines = [l for l in r.lines if not l.startswith("Svt[")]
            error = _explain_error(encoder, "\n".join(lines), r.returncode)
            encoder_broken = any("Error while opening encoder" in l for l in lines)
            if encoder_broken:
                # Enkoder nie wystartował – ale często przez sam plik (np. uszkodzone klatki o złym rozmiarze).
                # Szybki test na obrazie testowym: działa → problem tylko tego pliku, kolejka idzie dalej.
                works, why = encoder_works(bins.ffmpeg, encoder, ten_bit)
                if works:
                    encoder_broken = False
                    error += " (Enkoder działa – problem dotyczy tylko tego pliku.)"
                else:
                    log.warning("Test enkodera %s nieudany: %s", encoder, why)
            self._fail(job, error)
            self.db.update_job(job["id"], log_tail="\n".join(list(lines)[-60:] + [f"(kod wyjścia {r.returncode})"]))
            if encoder_broken:  # kolejne pliki skończyłyby się tak samo
                with self._lock:
                    self._running = False
                    self._message = {"kind": "bad", "text": (
                        f"Enkoder {encoder} nie uruchomił się – kolejka wstrzymana. "
                        "Wybierz inny enkoder albo uruchom Diagnostykę.")}
            log.warning("Błąd kodowania %s: %s", f["rel_path"], lines[-3:])
            return

        if not is_sample:
            # --- czy obraz wyniku to naprawdę to samo nagranie (uszkodzone nagłówki potrafią zamienić
            #     cały wynik w śmieci, choć plik jest poprawny technicznie)
            strippable = param_set_types(f["probe"]) is not None
            fake_headers = strippable and (r.fake_headers > 0 or any(PARAMSET_ERR_RE.search(l) for l in r.lines))
            vis = None if fake_headers else self._visual_check(bins, f, part, duration)
            if strippable and (fake_headers or (vis is not None and not vis["ok"])):
                why = ("fałszywe nagłówki strumienia w uszkodzonym oryginale" if fake_headers
                       else f"obraz nie zgadzał się z oryginałem ({visual.describe(vis)})")
                log.info("%s: %s – druga próba bez nagłówków wewnątrz strumienia", f["rel_path"], why)
                remove_quietly(part)
                try:
                    cmd, notes2 = build_command(bins.ffmpeg, f["path"], str(part), f["probe"], info, encoder, quality,
                                                ten_bit, target_bpp, container, None,
                                                creation_time=iso_utc(source_times(f["path"])[0]), fixed_size=fixed,
                                                strip_param_sets=True)
                except ValueError as exc:
                    return self._fail(job, str(exc))
                notes = ([container_note] if container_note else []) + notes2 + [n for n in notes if n not in notes2]
                notes.append(f"Uszkodzony oryginał ({why}) – zakodowano z pominięciem nagłówków wewnątrz strumienia "
                             "(zostają prawdziwe z opisu ścieżki).")
                self.db.update_job(job["id"], command=subprocess.list2cmdline(cmd), notes_json=json.dumps(notes))
                with self._lock:
                    if self._current:
                        self._current.update(progress=0.0, out_size=0, eta=None, phase="encode")
                r = self._run_ffmpeg(cmd, media_duration, low_priority)
                if r.aborted:
                    return self._handle_abort(job, r.aborted, part)
                if r.returncode != 0 or not part.exists() or part.stat().st_size == 0:
                    vis = {"ok": False, "scores": [], "bad": 0, "checked": 0}
                else:
                    vis = self._visual_check(bins, f, part, duration)
                encode_wall = time.time() - started
            if vis is not None and not vis["ok"]:
                # Nie da się zakodować tak, żeby obraz zgadzał się z oryginałem – oryginał trafia do archiwum
                # bez zmian (nic nie tracimy).
                remove_quietly(part)
                msg = (f"{VISUAL_FAIL_PREFIX} ({visual.describe(vis)}) – do archiwum trafi kopia oryginału bez zmian"
                       if vis.get("checked") else
                       f"{VISUAL_FAIL_PREFIX} (nie udało się zakodować czytelnego obrazu) – do archiwum trafi kopia "
                       "oryginału bez zmian")
                self.db.update_job(job["id"], status="cancelled", error=msg, finished_at=time.time(), progress=1.0,
                                   notes_json=json.dumps(notes))
                self.db.add_jobs([f["id"]], "copy")
                self.notify_added([f["id"]])
                log.warning("Obraz niezgodny: %s – kopia oryginału (%s)", f["rel_path"], visual.describe(vis))
                return

        fps = r.frames / encode_wall if encode_wall > 0 and r.frames else None
        out_size = part.stat().st_size
        if r.video_decode_errors >= DAMAGED_VIDEO_MIN and not is_sample:
            notes.append(f"Oryginał ma uszkodzone klatki obrazu ({r.video_decode_errors} błędów odczytu) – zakodowano to, "
                         "co dało się odczytać (tak jak pokazuje odtwarzacz). Wynik to czysty plik bez błędów.")

        if not is_sample and f.get("size") and out_size >= NO_GAIN_RATIO * f["size"]:
            # trudny materiał (np. dym/cząsteczki) albo oryginał już dobrze skompresowany – nie przyjmujemy wyniku
            remove_quietly(part)
            msg = (f"{NO_GAIN_PREFIX} (wynik {_mb(out_size)} z {_mb(f['size'])}) – "
                   "do archiwum trafi kopia oryginału bez zmian")
            self.db.update_job(job["id"], status="cancelled", error=msg, finished_at=time.time(), progress=1.0,
                               out_size=out_size, fps=fps, notes_json=json.dumps(notes))
            self.db.add_jobs([f["id"]], "copy")
            self.notify_added([f["id"]])
            log.info("Bez zysku: %s (%s z %s) – kopia oryginału", f["rel_path"], _mb(out_size), _mb(f["size"]))
            return

        if is_sample:
            try:
                os.replace(part, final)
            except OSError as exc:
                remove_quietly(part)
                return self._fail(job, f"Nie udało się zapisać próbki: {exc}")
            self.db.update_job(job["id"], status="done", finished_at=time.time(), progress=1.0,
                               out_size=out_size, speed=media_duration / encode_wall, fps=fps)
            self.db.set_sample_result(f["id"], int(out_size / media_duration * duration), fps, encoder, quality)
            self._extract_original_fragment(bins.ffmpeg, f, sample_range)
            self._notify_done()
            return

        # --- weryfikacja przed nadaniem właściwej nazwy
        problems, abort, vnotes = self._verify_file(bins, part, f["probe"], verify.expected_codec(encoder),
                                                    settings["verify_mode"], low_priority, src_path=f["path"])
        if abort:
            return self._handle_abort(job, abort, part)
        if not problems and any(n.startswith(AUDIO_INHERITED_PREFIX) for n in vnotes):
            # oryginał ma uszkodzony dźwięk – zamiast kopiować uszkodzenia, przekoduj dźwięk do czystego AAC
            fixed, abort, fix_notes = self._repair_audio(bins, part, f, container, encoder, settings, low_priority)
            if abort:
                return self._handle_abort(job, abort, part)
            if fixed:
                vnotes = [n for n in vnotes if not n.startswith(AUDIO_INHERITED_PREFIX)]
                out_size = part.stat().st_size
            vnotes += fix_notes
        notes += vnotes
        now = time.time()
        if problems:
            remove_quietly(part)
            msg = "; ".join(problems)
            log.warning("Weryfikacja nieudana %s: %s", f["rel_path"], msg)
            return self._fail(job, "Weryfikacja nieudana: " + msg, verify_status="failed", verify_error=msg,
                              verified_at=now, out_size=out_size)
        try:
            os.replace(part, final)
            copy_times(f["path"], final)  # data modyfikacji i utworzenia jak w oryginale
        except OSError as exc:
            remove_quietly(part)
            return self._fail(job, f"Nie udało się zapisać wyniku: {exc}")
        total_wall = time.time() - started
        self.db.update_job(job["id"], status="done", finished_at=time.time(), progress=1.0, out_size=out_size,
                           speed=media_duration / total_wall if total_wall > 0 else None, fps=fps,
                           verify_status="passed", verified_at=now, notes_json=json.dumps(notes))
        self._drop_superseded_copy(f, final, out_dir)
        self._notify_done()
        log.info("Gotowe: %s → %s (%.1f MB)", f["rel_path"], final, out_size / 1e6)

    # ------------------------------------------------------------------ kopie i przeniesienia
    def _archive_transfer(self, job: dict, f: dict) -> None:
        out_dir = resolve_output_dir(f["root"], f.get("output_dir"))
        target_job = None
        if job["kind"] == "copy":
            src = Path(f["path"])
            dest = Path(out_dir) / f["rel_path"]
        else:
            target_job = self.db.get_job(job["target_job_id"]) if job.get("target_job_id") else None
            if not target_job or not target_job.get("output_path"):
                return self._fail(job, "Brak zweryfikowanego wyniku do przeniesienia")
            src = Path(target_job["output_path"])
            # Przenosić wolno wyłącznie nasze własne wyniki z _gyvt_staging – nigdy oryginały.
            if not is_inside(src, Path(f["root"]) / STAGING_DIR_NAME):
                return self._fail(job, "Przenosić można tylko pliki z folderu _gyvt_staging")
            dest = output_path(out_dir, f["root"], f["rel_path"], src.suffix.lstrip(".") or "mp4",
                               self.settings().get("name_suffix") or "")

        if not src.exists():
            return self._fail(job, f"Plik źródłowy nie istnieje: {src}")
        if same_file(src, dest) or same_file(dest, f["path"]):
            return self._fail(job, "Cel wskazuje na plik źródłowy – zmień folder docelowy", pause=True)
        size = src.stat().st_size

        superseded = self._superseded_encode(f, out_dir) if job["kind"] == "copy" else None
        own_copy = (job["kind"] == "copy" and dest.exists() and dest.stat().st_size != size
                    and self.db.wrote_path(f["id"], str(dest), before_job=job["id"]))
        if dest.exists() and superseded and same_file(dest, superseded["output_path"]):
            pass  # pod tą nazwą leży nasz wynik kompresji (bez dopisku) – kopia oryginału go zastąpi
        elif own_copy:
            pass  # nasza wcześniejsza kopia tego pliku jest uszkodzona/niepełna – zastępujemy ją
        elif dest.exists():
            # Ten sam plik już jest na miejscu (np. po przerwanej operacji) – nic do zrobienia.
            if dest.stat().st_size == size:
                if job["kind"] == "move":
                    remove_quietly(src)
                    self.db.update_job(target_job["id"], output_path=str(dest))
                self.db.update_job(job["id"], status="done", finished_at=time.time(), progress=1.0,
                                   output_path=str(dest), out_size=size)
                if superseded:
                    self._drop_superseded_encode(f, superseded, dest, out_dir)
                return
            return self._fail(job, f"W folderze docelowym jest już inny plik o tej nazwie: {dest} – nie nadpisuję")

        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return self._fail(job, f"Nie mogę utworzyć folderu {dest.parent}: {exc}", pause=True)

        started = time.time()
        self.db.update_job(job["id"], status="running", started_at=started, output_path=str(dest),
                           source_path=str(src), media_duration=f.get("duration"), error=None)
        with self._lock:
            self._abort = None
            self._current = self._current_info(job, f, "", "", 0.0, str(dest), phase=job["kind"])
            self._current["source_size"] = size

        same_disk = False
        try:
            same_disk = os.stat(src).st_dev == os.stat(dest.parent).st_dev
        except OSError:
            pass

        if job["kind"] == "move" and same_disk:
            try:
                os.replace(src, dest)  # ten sam dysk: natychmiastowa zmiana nazwy
                copy_times(f["path"], dest)
            except OSError as exc:
                return self._fail(job, f"Nie udało się przenieść: {exc}")
        else:
            try:
                if shutil.disk_usage(dest.parent).free < size + FREE_SPACE_MARGIN:
                    return self._pause_with(job, "Za mało miejsca na dysku docelowym. Kolejka wstrzymana.")
            except OSError:
                pass
            part = part_path(dest)
            result = self._copy_with_progress(src, part, size)
            if result == "aborted":
                with self._lock:
                    abort = self._abort or "requeue"
                return self._handle_abort(job, abort, part)
            if result is not None:
                remove_quietly(part)
                return self._fail(job, result)
            if part.stat().st_size != size:
                remove_quietly(part)
                return self._fail(job, "Kopia ma inny rozmiar niż źródło – usunięta")
            try:
                os.replace(part, dest)
                copy_times(f["path"], dest)  # daty jak w oryginale (także przy przenoszeniu z _gyvt_staging)
            except OSError as exc:
                remove_quietly(part)
                return self._fail(job, f"Nie udało się zapisać kopii: {exc}")
            if job["kind"] == "move":
                remove_quietly(src)

        if job["kind"] == "move":
            self.db.update_job(target_job["id"], output_path=str(dest))
            self._remove_empty_dirs(src.parent, Path(f["root"]) / STAGING_DIR_NAME)
        wall = time.time() - started
        self.db.update_job(job["id"], status="done", finished_at=time.time(), progress=1.0, out_size=size,
                           speed=(size / wall) if wall > 0 else None)
        if superseded:
            self._drop_superseded_encode(f, superseded, dest, out_dir)

    def _notify_done(self) -> None:
        if self.on_encode_done:
            try:
                self.on_encode_done()
            except Exception:
                log.exception("Błąd po zakończeniu kodowania")

    def _drop_superseded_copy(self, f: dict, final: Path, out_dir: str) -> None:
        """Jeśli wcześniej do archiwum trafiła kopia oryginału (np. "skopiuj też nieskompresowane"),
        a teraz jest zweryfikowany plik po kompresji pod inną nazwą – usuń naszą kopię, żeby nie było duplikatu.
        Dotyczy wyłącznie kopii w folderze docelowym, nigdy oryginału."""
        copy_job = self.db.latest_job(f["id"], ("copy",))
        if not copy_job or copy_job["status"] != "done" or not copy_job.get("output_path"):
            return
        copy_path = copy_job["output_path"]
        if same_file(copy_path, final) or same_file(copy_path, f["path"]) or not is_inside(copy_path, out_dir):
            self.db.update_job(copy_job["id"], status="cancelled", error="Zastąpiona plikiem po kompresji")
            return
        remove_quietly(copy_path)
        self.db.update_job(copy_job["id"], status="cancelled", error="Zastąpiona plikiem po kompresji")

    def _visual_check(self, bins: Any, f: dict, part: Path, duration: float) -> dict | None:
        """Porównanie kilku klatek wyniku z oryginałem (patrz visual.py). None = nie dało się sprawdzić."""
        with self._lock:
            if self._current:
                self._current.update(phase="visual")
        try:
            res = visual.compare(bins.ffmpeg, f["path"], str(part), duration)
        except Exception as exc:  # porównanie to dodatkowe zabezpieczenie – jego błąd nie blokuje kodowania
            log.warning("Porównanie obrazu %s nieudane: %s", f["rel_path"], exc)
            return None
        return res if res.get("checked") else None

    def _superseded_encode(self, f: dict, out_dir: str) -> dict | None:
        """Gotowy wynik kompresji tego pliku w folderze docelowym (zastąpi go kopia oryginału)."""
        # ostatni *gotowy* wynik – nie ostatnie zadanie: ponowne kodowanie, które się nie udało (obraz niezgodny,
        # bez zysku), jest nowsze, a stary wynik dalej leży w archiwum i ma zniknąć po skopiowaniu oryginału
        enc = self.db.latest_job(f["id"], ("encode",), status="done")
        if not enc or not enc.get("output_path") or not os.path.exists(enc["output_path"]):
            return None
        out = enc["output_path"]
        if same_file(out, f["path"]) or not is_inside(out, out_dir):
            return None
        return enc

    def _drop_superseded_encode(self, f: dict, enc: dict, dest: Path, out_dir: str) -> None:
        """Po skopiowaniu oryginału do archiwum usuń wcześniejszy wynik kompresji (np. większy od oryginału).
        Wyłącznie plik w folderze docelowym, nigdy oryginał."""
        out = enc["output_path"]
        if not same_file(out, dest) and not same_file(out, f["path"]) and is_inside(out, out_dir):
            remove_quietly(Path(out))
        old = enc.get("out_size") or 0
        msg = (f"{NO_GAIN_PREFIX} (wynik {_mb(old)} z {_mb(f.get('size') or 0)}) – zastąpiony kopią oryginału"
               if old >= NO_GAIN_RATIO * (f.get("size") or 0) else "Zastąpiony kopią oryginału")
        self.db.update_job(enc["id"], status="cancelled", error=msg)
        self.mark_changed(f["id"])

    def _copy_with_progress(self, src: Path, dest: Path, size: int) -> str | None:
        """Kopiuje w kawałkach z postępem. Zwraca None (ok), "aborted" albo komunikat błędu."""
        chunk = 8 * 1024 * 1024
        done = 0
        started = time.time()
        try:
            with open(src, "rb") as fin, open(dest, "wb") as fout:
                while True:
                    with self._lock:
                        if self._abort:
                            return "aborted"
                    buf = fin.read(chunk)
                    if not buf:
                        break
                    fout.write(buf)
                    done += len(buf)
                    elapsed = time.time() - started
                    with self._lock:
                        if self._current:
                            rate = done / elapsed if elapsed > 0 else None
                            self._current.update(progress=done / size if size else 1.0, rate=rate,
                                                 out_size=done,
                                                 eta=((size - done) / rate) if rate else None)
        except OSError as exc:
            return f"Błąd kopiowania: {exc}"
        return None

    @staticmethod
    def _remove_empty_dirs(start: Path, stop_at: Path) -> None:
        """Po przeniesieniu sprząta puste podfoldery _gyvt_staging (łącznie z nim samym)."""
        current = start
        while is_inside(current, stop_at):
            try:
                os.rmdir(current)  # usuwa tylko pusty folder
            except OSError:
                return
            if same_file(current, stop_at):
                return
            current = current.parent

    def _update_progress(self, block: dict[str, str], media_duration: float,
                         base: float = 0.0, span: float = 1.0) -> None:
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
                cur["progress"] = min(1.0, base + span * min(1.0, out_time / media_duration))
            if speed and speed > 0:
                cur["speed"] = speed
            if fps:
                cur["fps"] = fps
            if cur.get("phase") == "encode":
                if size:
                    cur["out_size"] = size
                if cur["speed"] and out_time is not None:
                    cur["eta"] = max(0.0, (media_duration - out_time) / cur["speed"])
                p = cur["progress"]
                # Na początku muxer buforuje dane, więc rzetelny szacunek jest możliwy dopiero później.
                if p and p > 0.1 and cur["out_size"] > 2_000_000:
                    cur["est_final"] = int(cur["out_size"] / p)
            elif cur["speed"] and out_time is not None:
                remaining = (1.0 - cur["progress"]) * (cur["media_duration"] or 0)
                cur["eta"] = max(0.0, remaining / cur["speed"])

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
