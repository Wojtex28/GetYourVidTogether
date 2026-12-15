"""Wszystko, co dotyczy uruchamiania ffmpeg/ffprobe i czytania ich wyników."""

from __future__ import annotations

import json
import os
import shutil
import logging
import subprocess
import sys
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

# Na Windowsie każdy proces potomny otwierałby własne okno konsoli – to je ukrywa.
log = logging.getLogger(__name__)

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def run(args: list[str], timeout: float | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        creationflags=_NO_WINDOW,
    )


def run_bytes(args: list[str], timeout: float | None = None) -> subprocess.CompletedProcess:
    """Jak run(), ale stdout jako bajty (np. surowe klatki obrazu)."""
    return subprocess.run(
        args,
        capture_output=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        creationflags=_NO_WINDOW,
    )


_BELOW_NORMAL = 0x00004000  # BELOW_NORMAL_PRIORITY_CLASS


def popen(args: list[str], low_priority: bool = False, all_cores: bool = False) -> subprocess.Popen:
    """Długo działający proces (kodowanie): stdout i stderr jako potoki tekstowe.
    low_priority=True obniża priorytet, żeby komputer dało się normalnie używać.
    all_cores=True wyłącza dla procesu oszczędzanie energii Windows 11 (EcoQoS) – inaczej proces bez okna
    trafia na procesorach Intel 12.+ gen. tylko na rdzenie E."""
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = _NO_WINDOW | (_BELOW_NORMAL if low_priority else 0)
    elif low_priority:
        kwargs["preexec_fn"] = lambda: os.nice(10)
    proc = subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        **kwargs,
    )
    if sys.platform == "win32" and all_cores:
        _disable_power_throttling(proc)
    return proc


def _disable_power_throttling(proc: subprocess.Popen) -> None:
    """Windows 11 traktuje procesy bez okna jako „w tle” i włącza im EcoQoS – na procesorach z rdzeniami
    P i E trafiają wtedy tylko na rdzenie E (kodowanie SVT-AV1 dużo wolniej). Z opcją „Wszystkie rdzenie”
    prosimy system, żeby tego nie robił. Błąd nie jest krytyczny – kodowanie działa dalej jak wcześniej."""
    try:
        import ctypes
        from ctypes import wintypes

        class _PowerThrottlingState(ctypes.Structure):
            _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG), ("StateMask", wintypes.ULONG)]

        process_power_throttling = 4            # PROCESS_INFORMATION_CLASS.ProcessPowerThrottling
        execution_speed = 0x1                    # PROCESS_POWER_THROTTLING_EXECUTION_SPEED
        state = _PowerThrottlingState(1, execution_speed, 0)  # kontrolujemy EXECUTION_SPEED, stan = wyłączone
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.SetProcessInformation.restype = wintypes.BOOL
        handle = wintypes.HANDLE(int(proc._handle))  # type: ignore[attr-defined]
        if not kernel32.SetProcessInformation(handle, process_power_throttling, ctypes.byref(state),
                                              ctypes.sizeof(state)):
            log.debug("SetProcessInformation(PowerThrottling) nie powiodło się: %s", ctypes.get_last_error())
    except Exception:  # noqa: BLE001
        log.debug("Nie udało się wyłączyć oszczędzania energii dla ffmpeg", exc_info=True)


@dataclass
class Binaries:
    ffmpeg: str | None
    ffprobe: str | None


def find_binaries(cfg: dict) -> Binaries:
    conf = cfg.get("ffmpeg", {})

    def resolve(configured: str, name: str) -> str | None:
        if configured:
            return configured if os.path.isfile(configured) else None
        return shutil.which(name)

    return Binaries(
        ffmpeg=resolve(conf.get("ffmpeg_path", ""), "ffmpeg"),
        ffprobe=resolve(conf.get("ffprobe_path", ""), "ffprobe"),
    )


def version_line(binary: str | None) -> str | None:
    if not binary:
        return None
    try:
        res = run([binary, "-hide_banner", "-version"], timeout=15)
        first = (res.stdout or res.stderr).splitlines()
        return first[0].strip() if first else None
    except (OSError, subprocess.SubprocessError):
        return None


# --------------------------------------------------------------------------- probe

class ProbeError(Exception):
    pass


def probe(ffprobe: str, path: str, timeout: float = 120) -> dict[str, Any]:
    try:
        res = run(
            [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise ProbeError(f"ffprobe nie odpowiedział w {int(timeout)} s")
    except OSError as exc:
        raise ProbeError(f"Nie udało się uruchomić ffprobe: {exc}")
    if res.returncode != 0:
        msg = (res.stderr or "").strip().splitlines()
        raise ProbeError(msg[-1] if msg else f"ffprobe zakończył się kodem {res.returncode}")
    try:
        return json.loads(res.stdout)
    except json.JSONDecodeError:
        raise ProbeError("ffprobe zwrócił nieczytelne dane")


def _num(value: Any) -> float | None:
    try:
        f = float(value)
        return f if f == f and f > 0 else None  # odrzuca NaN i <= 0
    except (TypeError, ValueError):
        return None


def _rate(value: str | None) -> float | None:
    if not value or value in ("0/0", "0"):
        return None
    try:
        f = float(Fraction(value))
        return f if f > 0 else None
    except (ValueError, ZeroDivisionError):
        return None


def _tag(stream: dict, *names: str) -> str | None:
    tags = {k.lower(): v for k, v in (stream.get("tags") or {}).items()}
    for name in names:
        # MKV zapisuje np. "BPS" albo "BPS-eng"
        for key, val in tags.items():
            if key == name.lower() or key.startswith(name.lower() + "-"):
                return val
    return None


def _bit_depth(stream: dict) -> int:
    raw = stream.get("bits_per_raw_sample")
    if raw and str(raw).isdigit() and int(raw) > 0:
        return int(raw)
    pix = stream.get("pix_fmt") or ""
    for depth in (16, 12, 10):
        if str(depth) in pix:
            return depth
    return 8


def summarize(data: dict[str, Any], file_size: int) -> dict[str, Any]:
    """Wyciąga z surowego wyniku ffprobe to, czego potrzebuje raport."""
    streams = data.get("streams") or []
    fmt = data.get("format") or {}

    videos = [s for s in streams if s.get("codec_type") == "video"
              and not (s.get("disposition") or {}).get("attached_pic")]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    subs = [s for s in streams if s.get("codec_type") == "subtitle"]
    others = [s for s in streams if s.get("codec_type") not in ("video", "audio", "subtitle")]

    duration = _num(fmt.get("duration"))
    total_bitrate = _num(fmt.get("bit_rate"))
    if not total_bitrate and duration:
        total_bitrate = file_size * 8 / duration

    audio_bitrate_known = 0.0
    audio_info = []
    for a in audios:
        br = _num(a.get("bit_rate")) or _num(_tag(a, "BPS"))
        if br:
            audio_bitrate_known += br
        audio_info.append({
            "index": a.get("index"),
            "codec": a.get("codec_name"),
            "channels": a.get("channels"),
            "sample_rate": a.get("sample_rate"),
            "bitrate": br,
            "language": _tag(a, "language"),
            "title": _tag(a, "title", "handler_name"),
        })

    out: dict[str, Any] = {
        "container": fmt.get("format_name"),
        "duration": duration,
        "total_bitrate": total_bitrate,
        "audio_tracks": len(audios),
        "subtitle_tracks": len(subs),
        "other_streams": len(others),
        "audio": audio_info,
        "video_streams": len(videos),
    }

    if not videos:
        return out

    v = videos[0]
    fps_avg = _rate(v.get("avg_frame_rate"))
    fps_r = _rate(v.get("r_frame_rate"))
    fps = fps_avg or fps_r

    video_bitrate = _num(v.get("bit_rate")) or _num(_tag(v, "BPS"))
    bitrate_estimated = False
    if not video_bitrate and total_bitrate:
        # OBS w MKV nie zapisuje bitrate ścieżki – liczymy z całości minus znane audio.
        # Nieznane audio przyjmujemy jako 160 kb/s na ścieżkę.
        unknown_audio = sum(1 for a in audio_info if not a["bitrate"]) * 160_000
        video_bitrate = max(total_bitrate - audio_bitrate_known - unknown_audio, total_bitrate * 0.5)
        bitrate_estimated = True

    transfer = (v.get("color_transfer") or "").lower()
    primaries = (v.get("color_primaries") or "").lower()
    hdr = transfer in ("smpte2084", "arib-std-b67") or primaries == "bt2020"

    vfr = bool(fps_avg and fps_r and abs(fps_avg - fps_r) / fps_r > 0.01)

    out.update({
        "vcodec": v.get("codec_name"),
        "vprofile": v.get("profile"),
        "width": v.get("width"),
        "height": v.get("height"),
        "fps": fps,
        "fps_r": fps_r,
        "vfr": vfr,
        "pix_fmt": v.get("pix_fmt"),
        "bit_depth": _bit_depth(v),
        "hdr": hdr,
        "color_transfer": v.get("color_transfer"),
        "video_bitrate": video_bitrate,
        "video_bitrate_estimated": bitrate_estimated,
    })
    return out


# --------------------------------------------------------------------------- encoders

def list_encoders(ffmpeg: str) -> set[str]:
    try:
        res = run([ffmpeg, "-hide_banner", "-encoders"], timeout=20)
    except (OSError, subprocess.SubprocessError):
        return set()
    names = set()
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) == 6 and parts[0][0] in "VAS":
            names.add(parts[1])
    return names
