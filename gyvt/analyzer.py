"""Szacowanie, ile da się zyskać na pliku, i rekomendacja: kompresuj / do rozważenia / nie warto.

To heurystyka oparta na "bitach na piksel" (bpp): ile bitów wideo przypada na jeden
piksel jednej klatki. Nagrania z OBS-a w wysokiej jakości mają często 0.15–0.5 bpp,
dobrze skompresowany AV1 z gier wygląda bardzo dobrze przy ~0.04–0.07 bpp.
Dokładne liczby da dopiero próbne kodowanie fragmentu (planowane w kolejnej wersji).
"""

from __future__ import annotations

from typing import Any

# Kodeki bezstratne / pośrednie – zawsze ogromny zysk.
LOSSLESS_CODECS = {
    "utvideo", "ffv1", "huffyuv", "ffvhuff", "rawvideo", "magicyuv", "prores",
    "dnxhd", "qtrle", "png", "cfhd", "lagarith", "v210", "r210",
}
# Nowoczesne kodeki – ponowna kompresja daje mniej i bardziej kosztuje jakość.
MODERN_CODECS = {"hevc", "vp9", "av1"}

REC_COMPRESS = "compress"
REC_MAYBE = "maybe"
REC_SKIP = "skip"
REC_ERROR = "error"


def _target_bpp(height: int, table: dict[str, float]) -> float:
    for limit in ("720", "1080", "1440", "2160"):
        if height <= int(limit):
            return float(table[limit])
    return float(table["max"])


def _bucket(height: int) -> str:
    for limit in ("720", "1080", "1440", "2160"):
        if height <= int(limit):
            return limit
    return "max"


def analyze(info: dict[str, Any], file_size: int, cfg: dict,
            calibration: dict[str, Any] | None = None) -> dict[str, Any]:
    """calibration = wynik calibration.compute() – jeśli ma dane dla tej rozdzielczości,
    zastępuje wartość z tabeli w config.toml."""
    acfg = cfg["analysis"]
    notes: list[str] = []

    if not info.get("video_streams"):
        return {"recommendation": REC_SKIP, "reason": "Brak ścieżki wideo", "notes": notes,
                "bpp": None, "est_size": None, "est_saving": None}

    w, h, fps = info.get("width"), info.get("height"), info.get("fps")
    duration, vbr = info.get("duration"), info.get("video_bitrate")
    codec = (info.get("vcodec") or "").lower()

    if not (w and h and fps and duration and vbr):
        return {"recommendation": REC_ERROR,
                "reason": "Nie da się odczytać rozdzielczości, długości lub bitrate",
                "notes": notes, "bpp": None, "est_size": None, "est_saving": None}

    if info.get("hdr"):
        notes.append("HDR – przy kodowaniu trzeba zachować metadane")
    if info.get("vfr"):
        notes.append("Zmienna liczba klatek (VFR) – zachowamy oryginalne znaczniki czasu")
    if info.get("audio_tracks", 0) > 1:
        notes.append(f"{info['audio_tracks']} ścieżki audio – wszystkie zostaną zachowane")
    if info.get("video_bitrate_estimated"):
        notes.append("Bitrate wideo oszacowany z rozmiaru pliku")

    bpp = vbr / (w * h * fps)
    target_bpp = _target_bpp(h, acfg["target_bpp"])
    calib = ((calibration or {}).get("buckets") or {}).get(_bucket(h))
    if calib:
        target_bpp = calib["bpp"]
        notes.append(f"Szacunek z {calib['n']} Twoich zakodowanych plików w tej rozdzielczości")
    target_bitrate = min(vbr * 0.8, target_bpp * w * h * fps)  # 0,8 = encoding.MAX_RATE_FRACTION

    video_bytes = vbr * duration / 8
    other_bytes = max(file_size - video_bytes, 0)  # audio, napisy, narzut kontenera
    est_size = int(other_bytes + target_bitrate * duration / 8)
    est_saving = 1 - est_size / file_size if file_size else 0.0

    base = {"bpp": bpp, "est_size": est_size, "est_saving": est_saving, "notes": notes,
            "target_bitrate": target_bitrate}

    if codec == "av1":
        return {**base, "recommendation": REC_SKIP, "reason": "Już w AV1",
                "est_size": file_size, "est_saving": 0.0}

    if codec in LOSSLESS_CODECS:
        return {**base, "recommendation": REC_COMPRESS,
                "reason": f"Kodek bezstratny/pośredni ({codec}) – ogromny zysk"}

    if est_saving >= acfg["compress_min_saving"]:
        rec, reason = REC_COMPRESS, f"Wysoki bitrate ({bpp:.2f} bpp)"
    elif est_saving >= acfg["maybe_min_saving"]:
        rec, reason = REC_MAYBE, f"Umiarkowany zysk ({bpp:.2f} bpp)"
    else:
        rec, reason = REC_SKIP, f"Już dobrze skompresowany ({bpp:.2f} bpp)"

    if codec in MODERN_CODECS and rec == REC_COMPRESS and est_saving < 0.6:
        rec = REC_MAYBE
        reason = f"Już {codec.upper()} – zysk możliwy, ale ponowna kompresja kosztuje jakość"

    return {**base, "recommendation": rec, "reason": reason}
