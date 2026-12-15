"""Diagnostyka: czy ffmpeg jest, jakie enkodery naprawdę działają na tym komputerze i jak szybko.

Sama obecność enkodera w ffmpeg nic nie znaczy (np. av1_nvenc jest w każdej
paczce, ale działa tylko na RTX 40/50) – dlatego każdy kodujemy próbnie.
"""

from __future__ import annotations

import json
import re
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


def _test_encoder(ffmpeg: str, enc: dict, pix: str, frames: int = TEST_FRAMES) -> tuple[bool, float | None, str | None]:
    args = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", *TEST_INPUT,
            "-frames:v", str(frames), "-pix_fmt", pix, "-c:v", enc["name"], *enc["args"],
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
    return True, frames / elapsed if elapsed > 0 else None, None


def encoder_works(ffmpeg: str, encoder: str, ten_bit: bool) -> tuple[bool, str | None]:
    """Szybki test enkodera na obrazie testowym – czy błąd dotyczy enkodera, czy tylko jednego pliku."""
    enc = next((e for e in ENCODERS if e["name"] == encoder), None)
    if not enc:
        return True, None
    ok, _, err = _test_encoder(ffmpeg, enc, enc["pix10"] if ten_bit else enc["pix8"], frames=30)
    return ok, err


_HINTS = [
    (("libcuda", "nvcuda.dll", "cannot load cuda"), "Brak karty NVIDIA albo sterownika"),
    (("no capable devices", "unsupported device", "no nvenc capable", "driver does not support"),
     "Ta karta nie obsługuje tego kodeka (AV1 wymaga RTX 40/50) albo sterownik jest za stary"),
    (("amfrt64", "amf failed to initialise", "dll amf", "amf runtime"), "Brak karty AMD albo sterownika AMF"),
    (("mfx session", "mfx", "qsv", "libvpl"), "Brak obsługi Intel Quick Sync na tym komputerze"),
    (("10 bit encode not supported", "10-bit encode", "10bit not supported", "highbitdepth"), "Brak obsługi 10-bit"),
]


# Komunikaty dekodera oryginału (uszkodzone klatki źródła) – nie są przyczyną zatrzymania, tylko szumem.
_DECODER_NOISE = re.compile(
    r"^\[(h264|hevc|mpeg4|mpeg2video|vp8|vp9|av1|libdav1d|aac|mp3|mp3float|opus|ac3|eac3|flac|mjpeg) @ [^\]]*\]"
    r"|^\s*Last message repeated")
VIDEO_DECODER_ERR = re.compile(r"^\[(h264|hevc|mpeg4|mpeg2video|vp8|vp9|av1|libdav1d|mjpeg) @ ")
_GENERIC = re.compile(r"Conversion failed|Task finished with error code|Terminating thread with return code|"
                      r"Nothing was written into output file|^Exiting normally", re.I)
_ERROR_WORDS = ("error", "failed", "invalid", "cannot", "could not", "unable", "not supported", "conversion failed")


def _explain_error(encoder: str, stderr: str, code: int) -> str:
    if re.search(r"Frame dimensions are less than the minimum", stderr, re.I):
        return ("Uszkodzony oryginał – dekoder zwraca klatki o nieprawidłowym (zbyt małym) rozmiarze, których karta "
                "nie zakoduje. Jeśli plik nie odtwarza się poprawnie, użyj „Kopiuj bez zmian”.")
    lines = [l.strip() for l in stderr.splitlines() if l.strip()]
    decoder_lines = [l for l in lines if _DECODER_NOISE.search(l)]

    # 1) ffmpeg przerwał, bo większości klatek oryginału nie da się odczytać (kod 69)
    m = next((re.search(r"Decode error rate ([0-9.]+) exceeds maximum", l) for l in lines
              if "Decode error rate" in l), None)
    if m:
        return (f"Oryginał jest mocno uszkodzony – nie da się odczytać ok. {round(float(m.group(1)) * 100)}% klatek "
                "obrazu. Najbezpieczniej skopiować go do archiwum bez zmian.")

    # 2) uszkodzone informacje o kolorach w oryginale (swscale odmawia konwersji)
    if any("swscaler" in l and "Unsupported input" in l for l in lines):
        return ("Oryginał ma w uszkodzonych klatkach nieprawidłowe informacje o kolorach i konwersja obrazu "
                "się nie udała. Spróbuj „Ponów” (nowa wersja aplikacji to omija) albo skopiuj oryginał bez zmian.")

    # 2) rozdzielczość/format obrazu zmienia się w trakcie nagrania (np. gra w oknie)
    if any(("rotate @" in l or "transpose @" in l) and "Failed" in l for l in lines):
        return ("Uszkodzona klatka oryginału zawiera fałszywą informację o obrocie obrazu i filtry się wysypały. "
                "Spróbuj „Ponów” (nowa wersja aplikacji to omija) albo skopiuj oryginał bez zmian.")
    changes = [l for l in lines if "Reconfiguring filter graph because video parameters changed" in l
               or "Error reinitializing filters" in l]
    if changes:
        sizes = list(dict.fromkeys(re.findall(r"\b\d{2,5}x\d{2,5}\b", " ".join(changes))))
        return ("Parametry obrazu (np. rozdzielczość) zmieniają się w trakcie nagrania" +
                (f" ({', '.join(sizes[:4])})" if sizes else "") +
                " i enkoder tego nie obsłużył. Spróbuj „Ponów” albo skopiuj oryginał bez zmian.")

    # 3) właściwy powód: komunikat enkodera, a jeśli go nie ma – ostatnia linia z błędem, która nie jest szumem dekodera
    meaningful = [l for l in lines if not _DECODER_NOISE.search(l)]
    # ogólniki, które same niczego nie wyjaśniają
    generic = [l for l in meaningful if not _GENERIC.search(l)] or meaningful
    from_encoder = next((l for l in generic if f"{encoder} @" in l), None)
    specific = from_encoder
    if specific is None:
        specific = next((l for l in reversed(generic) if any(w in l.lower() for w in _ERROR_WORDS)), None)
    if specific is None:
        specific = generic[-1] if generic else (lines[-1] if lines else "")
    raw = re.sub(r"^(\[[^\]]*\]\s*)+", "", specific)  # bez prefiksów "[vist#0:0/h264 @ …] [dec:h264 @ …]"
    low = "\n".join(meaningful).lower()
    for needles, hint in _HINTS:
        if any(n in low for n in needles):
            return f"{hint} ({raw[:160]})" if raw else hint
    if len(decoder_lines) >= 20 and from_encoder is None:
        return (f"Oryginał ma uszkodzone klatki obrazu ({len(decoder_lines)} komunikatów dekodera)"
                + (f" – {raw[:200]}" if raw else "") + ". Można go skopiować do archiwum bez zmian.")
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
