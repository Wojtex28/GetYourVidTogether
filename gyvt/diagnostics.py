"""Diagnostyka: czy ffmpeg jest, jakie enkodery naprawdę działają na tym komputerze i jak szybko.

Sama obecność enkodera w ffmpeg nic nie znaczy (np. av1_nvenc jest w każdej
paczce, ale działa tylko na RTX 40/50) – dlatego każdy kodujemy próbnie.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from . import __version__
from .ffmpeg import find_binaries, list_encoders, run, version_line

log = logging.getLogger("gyvt.diag")

TEST_FRAMES = 120
TEST_INPUT = ["-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=60"]

# (nazwa, kodek, sprzęt, argumenty, pix_fmt 10-bit, pix_fmt 8-bit)
ENCODERS: list[dict[str, Any]] = [
    {"name": "av1_nvenc", "codec": "AV1", "hw": "NVIDIA (RTX 40/50)",
     "args": ["-preset", "p5", "-cq", "30"], "pix10": "p010le", "pix8": "yuv420p"},
    {"name": "av1_amf", "codec": "AV1", "hw": "AMD (RX 7000+)",
     "args": ["-quality", "balanced"], "pix10": "p010le", "pix8": "yuv420p"},
    {"name": "av1_qsv", "codec": "AV1", "hw": "Intel (Arc / Core Ultra)",
     "args": ["-preset", "medium"], "pix10": "p010le", "pix8": "nv12"},
    {"name": "libsvtav1", "codec": "AV1", "hw": "CPU",
     "args": ["-preset", "6", "-crf", "30"], "pix10": "yuv420p10le", "pix8": "yuv420p"},
    {"name": "hevc_nvenc", "codec": "HEVC", "hw": "NVIDIA",
     "args": ["-preset", "p5", "-cq", "26"], "pix10": "p010le", "pix8": "yuv420p"},
    {"name": "hevc_amf", "codec": "HEVC", "hw": "AMD",
     "args": ["-quality", "balanced"], "pix10": "p010le", "pix8": "yuv420p"},
    {"name": "hevc_qsv", "codec": "HEVC", "hw": "Intel",
     "args": ["-preset", "medium"], "pix10": "p010le", "pix8": "nv12"},
    {"name": "libx265", "codec": "HEVC", "hw": "CPU",
     "args": ["-preset", "fast", "-crf", "24"], "pix10": "yuv420p10le", "pix8": "yuv420p"},
]
PREFERENCE = ["av1_nvenc", "av1_amf", "av1_qsv", "libsvtav1", "hevc_nvenc", "hevc_amf", "hevc_qsv", "libx265"]


def _system_info() -> dict[str, Any]:
    info: dict[str, Any] = {
        "app_version": __version__,
        "python": sys.version.split()[0],
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "cpu_threads": os.cpu_count(),
        "cpu": platform.processor() or None,
        "gpus": [],
    }
    if sys.platform == "win32":
        try:
            res = run(["powershell", "-NoProfile", "-Command",
                       "(Get-CimInstance Win32_Processor).Name; '---';"
                       "(Get-CimInstance Win32_VideoController).Name"], timeout=20)
            cpu_part, _, gpu_part = res.stdout.partition("---")
            if cpu_part.strip():
                info["cpu"] = cpu_part.strip().splitlines()[0].strip()
            info["gpus"] = [g.strip() for g in gpu_part.splitlines() if g.strip()]
        except (OSError, subprocess.SubprocessError):
            pass
    elif sys.platform.startswith("linux"):
        try:
            with open("/proc/cpuinfo", encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("model name"):
                        info["cpu"] = line.split(":", 1)[1].strip()
                        break
        except OSError:
            pass
    return info


def _test_encoder(ffmpeg: str, enc: dict, pix: str) -> tuple[bool, float | None, str | None]:
    args = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", *TEST_INPUT,
            "-frames:v", str(TEST_FRAMES), "-pix_fmt", pix, "-c:v", enc["name"], *enc["args"],
            "-f", "null", "-"]
    start = time.perf_counter()
    try:
        res = run(args, timeout=90)
    except subprocess.TimeoutExpired:
        return False, None, "Przekroczony czas testu (90 s)"
    except OSError as exc:
        return False, None, str(exc)
    elapsed = time.perf_counter() - start
    if res.returncode != 0:
        return False, None, _explain_error(enc["name"], res.stderr or "", res.returncode)
    return True, TEST_FRAMES / elapsed if elapsed > 0 else None, None


_HINTS = [
    (("libcuda", "nvcuda.dll", "cannot load cuda"), "Brak karty NVIDIA albo sterownika"),
    (("no capable devices", "unsupported device", "no nvenc capable", "driver does not support"),
     "Ta karta nie obsługuje tego kodeka (AV1 wymaga RTX 40/50) albo sterownik jest za stary"),
    (("amfrt64", "amf failed to initialise", "dll amf", "amf runtime"), "Brak karty AMD albo sterownika AMF"),
    (("mfx session", "mfx", "qsv", "libvpl"), "Brak obsługi Intel Quick Sync na tym komputerze"),
    (("10 bit encode not supported", "10-bit", "p010", "pixel format"), "Brak obsługi 10-bit"),
]


def _explain_error(encoder: str, stderr: str, code: int) -> str:
    lines = [l.strip() for l in stderr.splitlines() if l.strip()]
    # Najbardziej konkretny jest zwykle pierwszy komunikat samego enkodera: "[av1_nvenc @ 0x…] …"
    specific = next((l for l in lines if l.startswith(f"[{encoder} @")), None) or (lines[0] if lines else "")
    raw = specific.split("] ", 1)[-1] if specific.startswith("[") else specific
    low = stderr.lower()
    for needles, hint in _HINTS:
        if any(n in low for n in needles):
            return f"{hint} ({raw[:160]})" if raw else hint
    return raw[:300] or f"Kod wyjścia {code}"


class Diagnostics:
    def __init__(self, cfg: dict, cache_file: Path):
        self.cfg = cfg
        self.cache_file = cache_file
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {"running": False, "result": None}
        try:  # ostatni wynik przetrwa restart aplikacji
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            self._state.update(result=cached.get("result"), finished_at=cached.get("finished_at"))
        except (OSError, ValueError):
            pass

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def quick(self) -> dict[str, Any]:
        """Szybka część bez testów kodowania – do nagłówka i ostrzeżeń w UI."""
        bins = find_binaries(self.cfg)
        return {
            "ffmpeg": bins.ffmpeg, "ffprobe": bins.ffprobe,
            "ffmpeg_ok": bool(bins.ffmpeg), "ffprobe_ok": bool(bins.ffprobe),
        }

    def start(self) -> None:
        with self._lock:
            if self._state["running"]:
                return
            self._state = {"running": True, "progress": "Start…", "result": self._state.get("result")}
        threading.Thread(target=self._run, name="diagnostics", daemon=True).start()

    def _set(self, **kw: Any) -> None:
        with self._lock:
            self._state.update(kw)

    def _run(self) -> None:
        try:
            result = self._collect()
            finished = time.time()
            self._set(result=result, error=None)
            try:
                self.cache_file.parent.mkdir(parents=True, exist_ok=True)
                self.cache_file.write_text(json.dumps({"result": result, "finished_at": finished}),
                                           encoding="utf-8")
            except OSError:
                log.warning("Nie udało się zapisać wyniku diagnostyki")
        except Exception as exc:
            log.exception("Diagnostyka przerwana")
            self._set(error=str(exc))
        finally:
            self._set(running=False, progress=None, finished_at=time.time())

    def _collect(self) -> dict[str, Any]:
        self._set(progress="Informacje o systemie")
        bins = find_binaries(self.cfg)
        result: dict[str, Any] = {
            "system": _system_info(),
            "ffmpeg": {"path": bins.ffmpeg, "version": version_line(bins.ffmpeg)},
            "ffprobe": {"path": bins.ffprobe, "version": version_line(bins.ffprobe)},
            "config": self.cfg.get("_paths"),
            "encoders": [],
            "recommended": None,
        }
        if not bins.ffmpeg:
            return result

        available = list_encoders(bins.ffmpeg)
        for enc in ENCODERS:
            entry = {"name": enc["name"], "codec": enc["codec"], "hw": enc["hw"],
                     "compiled": enc["name"] in available, "works": False,
                     "ten_bit": False, "fps": None, "error": None}
            if entry["compiled"]:
                self._set(progress=f"Test {enc['name']} (10-bit)")
                ok, fps, err = _test_encoder(bins.ffmpeg, enc, enc["pix10"])
                if ok:
                    entry.update(works=True, ten_bit=True, fps=fps)
                else:
                    self._set(progress=f"Test {enc['name']} (8-bit)")
                    ok8, fps8, err8 = _test_encoder(bins.ffmpeg, enc, enc["pix8"])
                    entry.update(works=ok8, fps=fps8, error=None if ok8 else (err8 or err))
            else:
                entry["error"] = "Brak w tej wersji ffmpeg"
            result["encoders"].append(entry)
            self._set(result=result)  # częściowe wyniki widać od razu w UI

        working = {e["name"] for e in result["encoders"] if e["works"]}
        result["recommended"] = next((n for n in PREFERENCE if n in working), None)
        return result
