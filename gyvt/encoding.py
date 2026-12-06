"""Budowanie komendy ffmpeg do kompresji jednego nagrania.

Zasady (patrz CLAUDE.md):
- wideo → AV1 (albo HEVC), wyjście 10-bit, kontener MKV,
- wszystkie ścieżki audio i napisy kopiowane 1:1, metadane i rozdziały zachowane,
- znaczniki czasu bez zmian (VFR zostaje VFR), znaczniki koloru/HDR przepisane ze źródła.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

STAGING_DIR_NAME = "_gyvt_staging"
PART_SUFFIX = ".gyvt-part.mkv"

QUALITY_PRESETS: dict[str, dict[str, Any]] = {
    "high": {"label": "Archiwalna", "description": "Najwyższa jakość, większe pliki",
             "offset": -3, "svt_preset": 5, "bpp_mult": 1.35},
    "balanced": {"label": "Zbalansowana", "description": "Wizualnie bez różnic przy normalnym oglądaniu",
                 "offset": 0, "svt_preset": 6, "bpp_mult": 1.0},
    "small": {"label": "Oszczędna", "description": "Mniejsze pliki, drobne straty widoczne przy uważnym oglądaniu",
              "offset": 4, "svt_preset": 7, "bpp_mult": 0.75},
}

ENCODER_CODEC = {
    "libsvtav1": "AV1", "av1_nvenc": "AV1", "av1_amf": "AV1", "av1_qsv": "AV1",
    "libx265": "HEVC", "hevc_nvenc": "HEVC", "hevc_amf": "HEVC", "hevc_qsv": "HEVC",
}
SUPPORTED_ENCODERS = list(ENCODER_CODEC)

_PIX10 = {"libsvtav1": "yuv420p10le", "libx265": "yuv420p10le"}
_PIX8 = {"av1_qsv": "nv12", "hevc_qsv": "nv12"}


def base_quality(height: int) -> int:
    """CRF/CQ dla AV1 w profilu 'Zbalansowana' – wyższe rozdzielczości znoszą wyższą wartość."""
    if height <= 720:
        return 28
    if height <= 1080:
        return 29
    if height <= 1440:
        return 31
    return 33


def quality_value(encoder: str, height: int, quality: str) -> int:
    q = base_quality(height) + QUALITY_PRESETS[quality]["offset"]
    if ENCODER_CODEC.get(encoder) == "HEVC":
        q -= 5  # skala CRF HEVC jest "przesunięta" względem AV1
    return q


def pix_fmt(encoder: str, ten_bit: bool) -> str:
    if ten_bit:
        return _PIX10.get(encoder, "p010le")
    return _PIX8.get(encoder, "yuv420p")


def video_args(encoder: str, info: dict, quality: str, ten_bit: bool, target_bpp: float) -> list[str]:
    h = int(info.get("height") or 1080)
    preset = QUALITY_PRESETS[quality]
    q = quality_value(encoder, h, quality)

    if encoder == "libsvtav1":
        return ["-c:v", "libsvtav1", "-preset", str(preset["svt_preset"]), "-crf", str(q),
                "-svtav1-params", "tune=0:film-grain=0"]
    if encoder == "av1_nvenc":
        return ["-c:v", "av1_nvenc", "-preset", "p6", "-tune", "hq", "-rc", "vbr", "-cq", str(q),
                "-b:v", "0", "-multipass", "fullres"]
    if encoder == "hevc_nvenc":
        args = ["-c:v", "hevc_nvenc", "-preset", "p6", "-tune", "hq", "-rc", "vbr", "-cq", str(q),
                "-b:v", "0", "-multipass", "fullres"]
        return args + (["-profile:v", "main10"] if ten_bit else [])
    if encoder == "libx265":
        return ["-c:v", "libx265", "-preset", "medium", "-crf", str(q), "-x265-params", "log-level=error"]

    # AMF / QSV: skale jakości różnią się między sterownikami, więc bezpieczniej
    # celować w bitrate wyliczony z tej samej tabeli bpp co szacunki w raporcie.
    w, fps = int(info.get("width") or 1920), float(info.get("fps") or 60)
    bitrate = target_bpp * preset["bpp_mult"] * w * h * fps
    if ENCODER_CODEC.get(encoder) == "HEVC":
        bitrate *= 1.3
    if info.get("video_bitrate"):
        bitrate = min(bitrate, float(info["video_bitrate"]))
    b = f"{int(bitrate / 1000)}k"
    args = ["-c:v", encoder, "-b:v", b, "-maxrate", f"{int(bitrate * 1.5 / 1000)}k",
            "-bufsize", f"{int(bitrate * 3 / 1000)}k"]
    if encoder.endswith("_amf"):
        args += ["-quality", "quality"]
    else:
        args += ["-preset", "slow"]
    return args


def _color_args(vstream: dict) -> list[str]:
    args: list[str] = []
    for src, opt in (("color_primaries", "-color_primaries"), ("color_transfer", "-color_trc"),
                     ("color_space", "-colorspace"), ("color_range", "-color_range")):
        val = vstream.get(src)
        if val and val not in ("unknown", "reserved", "unspecified"):
            args += [opt, val]
    return args


def build_command(
    ffmpeg: str,
    src: str,
    out: str,
    probe: dict,
    info: dict,
    encoder: str,
    quality: str,
    ten_bit: bool,
    target_bpp: float,
    sample: tuple[float, float] | None = None,
) -> tuple[list[str], list[str]]:
    """Zwraca (argumenty, uwagi). `sample` = (start, długość) dla próbnego fragmentu."""
    notes: list[str] = []
    streams = probe.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    if video is None:
        raise ValueError("Brak ścieżki wideo")

    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-v", "error"]
    if sample:
        cmd += ["-ss", f"{sample[0]:.3f}", "-t", f"{sample[1]:.3f}"]
    cmd += ["-i", src]

    maps = ["-map", f"0:{video['index']}"]
    sub_overrides: list[str] = []
    sub_idx = 0
    skipped = 0
    for s in streams:
        kind = s.get("codec_type")
        if s is video:
            continue
        if kind == "audio":
            maps += ["-map", f"0:{s['index']}"]
        elif kind == "subtitle":
            maps += ["-map", f"0:{s['index']}"]
            if s.get("codec_name") == "mov_text":  # napisy z MP4 nie wejdą do MKV bez konwersji
                sub_overrides += [f"-c:s:{sub_idx}", "srt"]
            sub_idx += 1
        elif kind == "attachment" and not sample:
            maps += ["-map", f"0:{s['index']}"]
        else:
            skipped += 1
    if skipped:
        notes.append(f"Pominięto {skipped} dodatkowych ścieżek (dane/okładki), których MKV nie potrzebuje")

    cmd += maps
    cmd += ["-map_metadata", "0", "-map_chapters", "-1" if sample else "0"]
    cmd += ["-c:a", "copy", "-c:s", "copy", "-c:t", "copy", *sub_overrides]
    cmd += video_args(encoder, info, quality, ten_bit, target_bpp)
    cmd += ["-pix_fmt", pix_fmt(encoder, ten_bit)]
    cmd += _color_args(video)
    cmd += ["-fps_mode", "passthrough", "-max_muxing_queue_size", "4096"]
    cmd += ["-progress", "pipe:1", "-nostats", "-f", "matroska", out]

    if info.get("hdr"):
        notes.append("HDR: znaczniki koloru przepisane ze źródła; metadane mastering display mogą nie zostać zachowane")
    return cmd, notes


def staging_path(root: str, rel_path: str) -> Path:
    """Ścieżka wyniku w _gyvt_staging z zachowaniem struktury folderów, zawsze .mkv."""
    rel = Path(rel_path)
    src = Path(root) / rel
    out_name = rel.stem + ".mkv"
    if rel.suffix.lower() != ".mkv":
        # Jeśli obok leży plik o tej samej nazwie w .mkv, nie nadpisujmy jego wyniku.
        if (src.parent / out_name).exists():
            out_name = f"{rel.stem}_{rel.suffix.lstrip('.').lower()}.mkv"
    return Path(root) / STAGING_DIR_NAME / rel.parent / out_name


def part_path(final: Path) -> Path:
    return final.with_name(final.stem + PART_SUFFIX)


def remove_quietly(path: str | os.PathLike | None) -> None:
    if not path:
        return
    try:
        os.remove(path)
    except OSError:
        pass
