"""Budowanie komendy ffmpeg do kompresji jednego nagrania.

Zasady (patrz CLAUDE.md):
- wideo → AV1 (albo HEVC), wyjście 10-bit, kontener MKV,
- wszystkie ścieżki audio i napisy kopiowane 1:1, metadane i rozdziały zachowane,
- znaczniki czasu bez zmian (VFR zostaje VFR), znaczniki koloru/HDR przepisane ze źródła.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

# v0.2 zapisywała wyniki do <folder>/_gyvt_staging – nazwa zostaje, żeby skaner nadal ją pomijał.
STAGING_DIR_NAME = "_gyvt_staging"
# Gdy skanowany jest cały dysk (np. F:\), folderu "obok" nie ma – wtedy wyniki idą tu.
ROOT_OUTPUT_NAME = "_gyvt_skompresowane"
PART_MARK = ".gyvt-part"

CONTAINERS = {
    "mp4": {"label": "MP4 (zalecany)", "description": "Działa wszędzie: Eksplorator, odtwarzacze, edytory, telefon"},
    "mkv": {"label": "MKV", "description": "Przyjmie każdy rodzaj ścieżek i napisów"},
    "same": {"label": "Jak oryginał", "description": "MKV zostaje MKV, reszta trafia do MP4"},
}

# Co MP4 umie przechować bez konwersji (reszta → automatycznie MKV).
MP4_AUDIO = {"aac", "mp3", "opus", "ac3", "eac3", "flac", "alac"}
TEXT_SUBS = {"mov_text", "subrip", "srt", "ass", "ssa", "webvtt", "text"}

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


# Limit bitrate'u wyniku względem oryginału. Przy stałej jakości (CRF/CQ) enkoder dokłada bity w trudnych scenach
# (dym, cząsteczki, szum, artefakty starego H.264) – nagranie z niskim bitrate'em potrafiło po AV1 urosnąć.
# Z limitem trudne fragmenty dostają co najwyżej tyle bitów, ile ten ułamek bitrate'u oryginału.
MAX_RATE_FRACTION = 0.8
# SVT-AV1 („capped CRF”) traktuje limit orientacyjnie: na trudnym materiale przekracza go o ok. 15–20%
# (test: limit 80% → wynik 95% oryginału, 65% → 79%). NVENC trzyma się limitu.
MAX_RATE_FRACTION_SVT = 0.65
MAX_RATE_BUFFER_S = 2.0
MAX_RATE_LIMIT = 100_000_000  # b/s – górna granica -maxrate w SVT-AV1 („must be between [0, 100000] kbps”)


def rate_cap_args(info: dict, fraction: float = MAX_RATE_FRACTION) -> list[str]:
    vbr = float(info.get("video_bitrate") or 0)
    if vbr <= 0:
        return []
    cap = vbr * fraction
    if cap > MAX_RATE_LIMIT:
        # nagrania o bardzo wysokim bitrate (np. OBS) i tak nie urosną; SVT-AV1 odrzuca limit powyżej 100 Mb/s
        return []
    return ["-maxrate", f"{int(cap / 1000)}k", "-bufsize", f"{int(cap * MAX_RATE_BUFFER_S / 1000)}k"]


def video_args(encoder: str, info: dict, quality: str, ten_bit: bool, target_bpp: float) -> list[str]:
    h = int(info.get("height") or 1080)
    preset = QUALITY_PRESETS[quality]
    q = quality_value(encoder, h, quality)
    cap = rate_cap_args(info, MAX_RATE_FRACTION_SVT if encoder == "libsvtav1" else MAX_RATE_FRACTION)

    if encoder == "libsvtav1":  # z -maxrate SVT-AV1 przechodzi w tryb „capped CRF”
        return ["-c:v", "libsvtav1", "-preset", str(preset["svt_preset"]), "-crf", str(q), *cap,
                "-svtav1-params", "tune=0:film-grain=0"]
    if encoder == "av1_nvenc":
        return ["-c:v", "av1_nvenc", "-preset", "p6", "-tune", "hq", "-rc", "vbr", "-cq", str(q),
                "-b:v", "0", *cap, "-multipass", "fullres"]
    if encoder == "hevc_nvenc":
        args = ["-c:v", "hevc_nvenc", "-preset", "p6", "-tune", "hq", "-rc", "vbr", "-cq", str(q),
                "-b:v", "0", *cap, "-multipass", "fullres"]
        return args + (["-profile:v", "main10"] if ten_bit else [])
    if encoder == "libx265":
        return ["-c:v", "libx265", "-preset", "medium", "-crf", str(q), *cap, "-x265-params", "log-level=error"]

    # AMF / QSV: skale jakości różnią się między sterownikami, więc bezpieczniej
    # celować w bitrate wyliczony z tej samej tabeli bpp co szacunki w raporcie.
    w, fps = int(info.get("width") or 1920), float(info.get("fps") or 60)
    bitrate = target_bpp * preset["bpp_mult"] * w * h * fps
    if ENCODER_CODEC.get(encoder) == "HEVC":
        bitrate *= 1.3
    if info.get("video_bitrate"):
        bitrate = min(bitrate, float(info["video_bitrate"]) * MAX_RATE_FRACTION)
    b = f"{int(bitrate / 1000)}k"
    args = ["-c:v", encoder, "-b:v", b, "-maxrate", f"{int(bitrate * 1.5 / 1000)}k",
            "-bufsize", f"{int(bitrate * 3 / 1000)}k"]
    if encoder.endswith("_amf"):
        args += ["-quality", "quality"]
    else:
        args += ["-preset", "slow"]
    return args


# Wartości, które spotyka się w prawdziwych nagraniach. Inne (np. trc log316) pojawiają się w uszkodzonych
# nagłówkach i nowy swscale odmawia z nimi konwersji („Unsupported input … trc:log316”).
_SANE_COLOR = {
    "color_primaries": {"bt709", "smpte170m", "bt470bg", "bt470m", "smpte240m", "bt2020", "smpte432", "smpte431"},
    "color_transfer": {"bt709", "smpte170m", "bt470bg", "bt470m", "smpte240m", "iec61966-2-1", "bt2020-10",
                       "bt2020-12", "smpte2084", "arib-std-b67"},
    "color_space": {"bt709", "smpte170m", "bt470bg", "fcc", "smpte240m", "bt2020nc", "bt2020c"},
    "color_range": {"tv", "pc"},
}


def _sane_color(vstream: dict, key: str) -> str | None:
    val = (vstream.get(key) or "").lower()
    return val if val in _SANE_COLOR[key] else None


def _color_args(vstream: dict) -> list[str]:
    args: list[str] = []
    for src, opt in (("color_primaries", "-color_primaries"), ("color_transfer", "-color_trc"),
                     ("color_space", "-colorspace"), ("color_range", "-color_range")):
        val = _sane_color(vstream, src)
        if val:
            args += [opt, val]
    return args


def color_lock_filter(vstream: dict) -> str:
    """Każda klatka dostaje informacje o kolorach z nagłówka oryginału (stan z początku nagrania).
    Uszkodzone klatki potrafią „zmienić” je w trakcie na śmieciowe wartości (np. trc log316) – wtedy swscale
    przerywa kodowanie. Zmienia tylko opis klatek, nie piksele."""
    parts = []
    for key, opt in (("color_primaries", "color_primaries"), ("color_transfer", "color_trc"),
                     ("color_space", "colorspace"), ("color_range", "range")):
        parts.append(f"{opt}={_sane_color(vstream, key) or 'unknown'}")
    return "setparams=" + ":".join(parts)


def choose_container(probe: dict, src_path: str, setting: str) -> tuple[str, str | None]:
    """Zwraca ("mp4" | "mkv", powód gdy MP4 nie dało rady)."""
    if setting == "mkv":
        return "mkv", None
    if setting == "same" and Path(src_path).suffix.lower() in (".mkv", ".webm"):
        return "mkv", None
    streams = probe.get("streams") or []
    for s in streams:
        kind, codec = s.get("codec_type"), (s.get("codec_name") or "").lower()
        if kind == "audio" and codec not in MP4_AUDIO:
            return "mkv", f"Zapisano jako MKV: MP4 nie obsługuje audio {codec}"
        if kind == "subtitle" and codec not in TEXT_SUBS:
            return "mkv", f"Zapisano jako MKV: MP4 nie obsługuje napisów {codec}"
        if kind == "attachment":
            return "mkv", "Zapisano jako MKV: plik ma załączniki (np. czcionki napisów)"
    return "mp4", None


# Nagłówki strumienia (SPS/PPS, w HEVC też VPS) wewnątrz danych obrazu. W MP4/MOV prawdziwe nagłówki są w opisie
# ścieżki (avcC/hvcC), więc wewnątrz strumienia można je pominąć – a w uszkodzonych klipach ShadowPlay losowe bajty
# udają takie nagłówki i nadpisują prawdziwe (cała dalsza część dekodowała się jako śmieci).
_PARAM_SET_TYPES = {"h264": "7|8", "hevc": "32|33|34"}
PARAMSET_ERR_RE = re.compile(r"sps_id \d+ out of range|non-existing PPS|crop values invalid|"
                             r"PPS id out of range|SPS id out of range|VPS \d+ does not exist", re.I)


def param_set_types(probe: dict) -> str | None:
    """Typy NAL do pominięcia, jeśli oryginał ma nagłówki w opisie ścieżki (MP4/MOV z H.264/HEVC), inaczej None."""
    fmt = ((probe.get("format") or {}).get("format_name") or "")
    if not any(k in fmt for k in ("mp4", "mov")):
        return None
    video = next((s for s in probe.get("streams") or [] if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    return _PARAM_SET_TYPES.get((video or {}).get("codec_name") or "")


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
    container: str = "mp4",
    sample: tuple[float, float] | None = None,
    creation_time: str | None = None,
    fixed_size: tuple[int, int] | None = None,
    strip_param_sets: bool = False,
) -> tuple[list[str], list[str]]:
    """Zwraca (argumenty, uwagi). `sample` = (start, długość) dla próbnego fragmentu.
    `fixed_size` = (szer., wys.) – stały rozmiar wyniku dla nagrań, w których rozdzielczość zmienia się w trakcie
    (np. gra w oknie): mniejsze fragmenty są skalowane z zachowaniem proporcji, reszta to czarne pasy."""
    notes: list[str] = []
    streams = probe.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    if video is None:
        raise ValueError("Brak ścieżki wideo")
    mp4 = container == "mp4"

    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-v", "error",
           # uszkodzone klatki oryginału nie przerywają kodowania – kodujemy to, co da się odczytać
           # (tak jak pokazuje odtwarzacz); wynik jest czystym plikiem bez błędów strumienia
           "-max_error_rate", "1.0"]
    if sample:
        cmd += ["-ss", f"{sample[0]:.3f}", "-t", f"{sample[1]:.3f}"]
    # Bez automatycznego obracania: uszkodzone klatki potrafią nieść fałszywą informację o obrocie obrazu
    # (SEI/display matrix) – ffmpeg wstawiał wtedy w połowie pliku filtr rotate/transpose, który się wysypywał
    # albo zmieniał wymiary obrazu (NVENC tego nie obsługuje). Nagrania z gier nigdy nie wymagają obrotu.
    types = param_set_types(probe) if strip_param_sets else None
    if types:  # pomiń nagłówki wewnątrz strumienia – zostają prawdziwe z opisu ścieżki
        cmd += ["-bsf:v", f"filter_units=remove_types={types}"]
    cmd += ["-noautorotate", "-i", src]

    maps = ["-map", f"0:{video['index']}"]
    sub_overrides: list[str] = []
    titles: list[str] = []
    sub_idx = 0
    out_idx = 1  # 0 = wideo
    skipped = 0
    for s in streams:
        kind = s.get("codec_type")
        if s is video:
            continue
        if kind in ("audio", "subtitle") and mp4:
            # MP4 nie przenosi tagu "title" – nazwy ścieżek (np. "Gra", "Mikrofon") zapisujemy jako handler_name.
            title = next((v for k, v in (s.get("tags") or {}).items() if k.lower() == "title"), None)
            if title:
                titles += [f"-metadata:s:{out_idx}", f"handler_name={title}"]
        if kind == "audio":
            maps += ["-map", f"0:{s['index']}"]
            out_idx += 1
        elif kind == "subtitle":
            maps += ["-map", f"0:{s['index']}"]
            out_idx += 1
            codec = s.get("codec_name")
            if mp4 and codec != "mov_text":
                sub_overrides += [f"-c:s:{sub_idx}", "mov_text"]
            elif not mp4 and codec == "mov_text":  # napisy z MP4 nie wejdą do MKV bez konwersji
                sub_overrides += [f"-c:s:{sub_idx}", "srt"]
            sub_idx += 1
        elif kind == "attachment" and not mp4 and not sample:
            maps += ["-map", f"0:{s['index']}"]
        else:
            skipped += 1
    if skipped:
        notes.append(f"Pominięto {skipped} dodatkowych ścieżek (dane/okładki/znaczniki czasu)")

    cmd += maps
    cmd += ["-map_metadata", "0", "-map_chapters", "-1" if sample else "0", *titles]
    cmd += ["-c:a", "copy", "-c:s", "copy"]
    if not mp4:
        cmd += ["-c:t", "copy"]
    cmd += sub_overrides
    cmd += video_args(encoder, info, quality, ten_bit, target_bpp)
    vf = [color_lock_filter(video)]
    if fixed_size:
        w, h = fixed_size
        vf += [f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos",
               f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2", "setsar=1"]
    cmd += ["-vf", ",".join(vf)]
    cmd += ["-pix_fmt", pix_fmt(encoder, ten_bit)]
    if mp4 and ENCODER_CODEC.get(encoder) == "HEVC":
        cmd += ["-tag:v", "hvc1"]  # bez tego HEVC w MP4 nie odtworzy się na Apple / w części odtwarzaczy
    cmd += _color_args(video)
    # vfr = znaczniki czasu jak w oryginale (bez wymuszania stałego fps), ale klatka-duplikat z tym samym
    # znacznikiem (zdarza się w ShadowPlay) zostaje pominięta, zamiast psuć kolejność w pliku MP4.
    cmd += ["-fps_mode", "vfr", "-max_muxing_queue_size", "4096"]
    fmt_tags = {k.lower(): v for k, v in ((probe.get("format") or {}).get("tags") or {}).items()}
    if not fmt_tags.get("creation_time") and creation_time:
        cmd += ["-metadata", f"creation_time={creation_time}"]  # „Data nośnika” w Windows i odtwarzaczach
    cmd += ["-progress", "pipe:1", "-nostats", "-f", "mp4" if mp4 else "matroska", out]

    if info.get("hdr"):
        notes.append("HDR: znaczniki koloru przepisane ze źródła; metadane mastering display mogą nie zostać zachowane")
    return cmd, notes


def _aac_bitrate(stream: dict) -> str:
    """Bitrate AAC przy przekodowaniu uszkodzonego dźwięku: nie mniej niż oryginał, 128–320 kb/s."""
    try:
        br = int(stream.get("bit_rate") or 0) // 1000
    except (TypeError, ValueError):
        br = 0
    if not br:
        return "192k"
    return f"{next((step for step in (128, 160, 192, 256, 320) if br <= step), 320)}k"


def audio_repair_command(ffmpeg: str, encoded: str, src: str, out: str, src_probe: dict,
                         container: str = "mp4") -> list[str]:
    """Obraz i napisy z gotowego wyniku bez zmian + dźwięk z oryginału przekodowany do AAC.
    Dla oryginałów z uszkodzonym AAC – wynik ma wtedy czysty dźwięk (nazwy ścieżek z wyniku)."""
    audio = [s for s in (src_probe.get("streams") or []) if s.get("codec_type") == "audio"]
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-v", "error", "-max_error_rate", "1.0",
           "-i", encoded, "-i", src, "-map", "0:v"]
    for s in audio:
        cmd += ["-map", f"1:{s['index']}"]
    cmd += ["-map", "0:s?", "-map_metadata", "0", "-map_chapters", "0"]
    for i, s in enumerate(audio):
        cmd += [f"-map_metadata:s:a:{i}", f"0:s:a:{i}", f"-b:a:{i}", _aac_bitrate(s)]
    cmd += ["-c:v", "copy", "-c:s", "copy", "-c:a", "aac", "-shortest",
            "-progress", "pipe:1", "-nostats", "-f", "mp4" if container == "mp4" else "matroska", out]
    return cmd


# Zmiana parametrów obrazu w trakcie nagrania. Linia „Reconfiguring…” jest na poziomie info (nie widać jej przy
# -v error), „Error reinitializing filters” – na poziomie błędu; łapiemy obie.
RECONFIG_RE = re.compile(r"Reconfiguring filter graph because video parameters changed|Error reinitializing filters", re.I)
_SIZE_RE = re.compile(r"\b(\d{2,5})x(\d{2,5})\b")


def size_for_changing_resolution(info: dict, reconfig_lines: list[str]) -> tuple[tuple[int, int], list[str]]:
    """Największa rozdzielczość, jaka wystąpiła w nagraniu (parzyste wymiary) + lista wszystkich."""
    sizes: list[tuple[int, int]] = []
    if info.get("width") and info.get("height"):
        sizes.append((int(info["width"]), int(info["height"])))
    for line in reconfig_lines:
        for m in _SIZE_RE.finditer(line):
            sizes.append((int(m.group(1)), int(m.group(2))))
    w, h = max(sizes, key=lambda wh: wh[0] * wh[1]) if sizes else (1920, 1080)
    seen = list(dict.fromkeys(f"{a}×{b}" for a, b in sizes))
    return (w - w % 2, h - h % 2), seen


def default_output_dir(root: str) -> str:
    """Domyślny folder docelowy: obok skanowanego, np. F:\\Plays2023 → F:\\Plays2023 (skompresowane).
    Dla całego dysku (F:\\) – podfolder _gyvt_skompresowane (skaner go pomija)."""
    root_path = Path(os.path.normpath(root))
    if root_path.parent == root_path or not root_path.name:
        return str(root_path / ROOT_OUTPUT_NAME)
    return str(root_path.parent / f"{root_path.name} (skompresowane)")


def resolve_output_dir(root: str, stored: str | None) -> str:
    return stored or default_output_dir(root)


NAME_SUFFIX_RE = re.compile(r"^[A-Za-z0-9 _\-\[\]()]{0,20}$")
NAME_SUFFIX_PRESETS = ["", "_av1", "-c", "-k"]


def clean_suffix(suffix: str | None) -> str:
    """Dopisek do nazwy pliku po kompresji (np. "_av1"). Tylko bezpieczne znaki, max 20."""
    suffix = (suffix or "").rstrip(" ")
    if not NAME_SUFFIX_RE.match(suffix):
        raise ValueError("Dopisek może mieć do 20 znaków: litery, cyfry, spacja i _ - [ ] ( )")
    return suffix


def output_path(output_dir: str, root: str, rel_path: str, ext: str, suffix: str = "") -> Path:
    """Ścieżka wyniku w folderze docelowym z zachowaniem struktury podfolderów.
    suffix = dopisek przed rozszerzeniem, np. klip.DVR_av1.mp4 (łatwo odróżnić od oryginału)."""
    rel = Path(rel_path)
    src = Path(root) / rel
    name = f"{rel.stem}{suffix}.{ext}"
    # Jeśli obok oryginału leży inny plik o tej samej nazwie (np. klip.mp4 i klip.mkv),
    # dopisz oryginalne rozszerzenie, żeby wyniki się nie nadpisały.
    try:
        twins = [n for n in os.listdir(src.parent)
                 if os.path.splitext(n)[0] == rel.stem and n != rel.name
                 and os.path.splitext(n)[1].lower() in (".mkv", ".mp4", ".mov", ".avi", ".flv", ".ts",
                                                         ".m2ts", ".webm", ".wmv")]
    except OSError:
        twins = []
    if twins:
        name = f"{rel.stem}_{rel.suffix.lstrip('.').lower()}{suffix}.{ext}"
    return Path(output_dir) / rel.parent / name


def part_path(final: Path) -> Path:
    """Plik roboczy: klip.gyvt-part.mp4 – właściwą nazwę dostaje dopiero po weryfikacji."""
    return final.with_name(final.stem + PART_MARK + final.suffix)


def same_file(a: str | os.PathLike, b: str | os.PathLike) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def is_inside(path: str | os.PathLike, base: str | os.PathLike) -> bool:
    p = os.path.normcase(os.path.abspath(path))
    b = os.path.normcase(os.path.abspath(base))
    try:
        return os.path.commonpath([p, b]) == b
    except ValueError:  # różne dyski na Windows
        return False


def remove_quietly(path: str | os.PathLike | None) -> None:
    if not path:
        return
    try:
        os.remove(path)
    except OSError:
        pass
