"""Weryfikacja zakodowanego pliku – zanim dostanie właściwą nazwę w folderze docelowym.

Sprawdzamy:
1. czy plik w ogóle da się odczytać (ffprobe),
2. czy długość zgadza się z oryginałem,
3. czy są te same ścieżki: jedno wideo w oczekiwanym kodeku, tyle samo ścieżek audio
   w tych samych kodekach (kopiowane 1:1) i tyle samo napisów,
4. czy całość (albo w trybie szybkim: 3 fragmenty) dekoduje się bez żadnego błędu.

Kroki 1–3 są tu jako czyste funkcje. Dekodowanie uruchamia kolejka (żeby mieć postęp
i możliwość przerwania), a ten moduł tylko buduje dla niej komendy.
"""

from __future__ import annotations

import re
from typing import Any

VERIFY_MODES = {
    "full": {"label": "Pełna (zalecana)", "description": "Dekoduje cały plik – najpewniejsza, trwa zwykle kilka razy krócej niż kodowanie"},
    "quick": {"label": "Szybka", "description": "Długość, ścieżki i dekodowanie 3 fragmentów (początek, środek, koniec)"},
}

QUICK_SEGMENT = 10.0


def _real_video(streams: list[dict]) -> list[dict]:
    return [s for s in streams if s.get("codec_type") == "video"
            and not (s.get("disposition") or {}).get("attached_pic")]


def _of(streams: list[dict], kind: str) -> list[dict]:
    return [s for s in streams if s.get("codec_type") == kind]


def _duration(probe: dict) -> float | None:
    try:
        d = float((probe.get("format") or {}).get("duration"))
        return d if d > 0 else None
    except (TypeError, ValueError):
        return None


def duration_tolerance(duration: float) -> float:
    """1 s albo 0,1% długości (90 min → 5,4 s) – kontenery liczą długość odrobinę inaczej."""
    return max(1.0, duration * 0.001)


def check_structure(out_probe: dict, src_probe: dict, expected_codec: str,
                    sample_length: float | None = None) -> list[str]:
    """Zwraca listę problemów (pusta = wszystko w porządku)."""
    problems: list[str] = []
    out_streams = out_probe.get("streams") or []
    src_streams = src_probe.get("streams") or []

    src_dur = sample_length or _duration(src_probe)
    out_dur = _duration(out_probe)
    if out_dur is None:
        problems.append("Nie da się odczytać długości wyniku")
    elif src_dur:
        diff = abs(out_dur - src_dur)
        if diff > duration_tolerance(src_dur):
            problems.append(f"Długość się nie zgadza: oryginał {src_dur:.1f} s, wynik {out_dur:.1f} s")

    videos = _real_video(out_streams)
    if len(videos) != 1:
        problems.append(f"Oczekiwano 1 ścieżki wideo, jest {len(videos)}")
    elif (videos[0].get("codec_name") or "").lower() != expected_codec:
        problems.append(f"Wideo w kodeku {videos[0].get('codec_name')}, oczekiwano {expected_codec}")

    src_audio = [(a.get("codec_name") or "").lower() for a in _of(src_streams, "audio")]
    out_audio = [(a.get("codec_name") or "").lower() for a in _of(out_streams, "audio")]
    if len(out_audio) != len(src_audio):
        problems.append(f"Ścieżki audio: oryginał {len(src_audio)}, wynik {len(out_audio)}")
    elif out_audio != src_audio:
        problems.append(f"Audio zmieniło kodek: {', '.join(src_audio)} → {', '.join(out_audio)}")

    src_subs = len(_of(src_streams, "subtitle"))
    out_subs = len(_of(out_streams, "subtitle"))
    if src_subs != out_subs and not sample_length:
        problems.append(f"Napisy: oryginał {src_subs}, wynik {out_subs}")
    return problems


def decode_commands(ffmpeg: str, path: str, mode: str, duration: float) -> list[tuple[list[str], float]]:
    """Komendy dekodowania do sprawdzenia: lista (argumenty, ile sekund materiału obejmuje)."""
    base = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error"]
    tail = ["-map", "0:v:0", "-map", "0:a?", "-f", "null", "-", "-progress", "pipe:1", "-nostats"]
    if mode != "quick" or duration <= QUICK_SEGMENT * 4:
        return [([*base, "-i", path, *tail], duration)]
    starts = [0.0, duration / 2 - QUICK_SEGMENT / 2, max(0.0, duration - QUICK_SEGMENT - 1)]
    return [([*base, "-ss", f"{s:.3f}", "-t", f"{QUICK_SEGMENT:.3f}", "-i", path, *tail], QUICK_SEGMENT)
            for s in starts]


# Komunikaty o kolejności znaczników czasu zgłasza "muxer" testowego wyjścia (null), a nie dekoder –
# pojawiają się np. gdy oryginał z ShadowPlay ma dwie klatki z tym samym czasem. Obraz dekoduje się
# poprawnie, więc to nie jest powód do odrzucenia pliku.
TIMESTAMP_NOISE = ("non monotonically increasing dts", "non monotonous dts", "non-monotonous dts",
                   "queue input is backward in time", "past duration")


AUDIO_DECODERS = ("aac", "mp3", "mp3float", "opus", "libopus", "ac3", "eac3", "flac", "alac", "vorbis", "mp2",
                  "pcm_s16le", "pcm_s24le", "truehd", "dts", "dca")


REPEAT_RE = re.compile(r"^\s*Last message repeated \d+ times?\s*$", re.I)


def split_decode_errors(lines: list[str]) -> tuple[list[str], list[str]]:
    """Dzieli błędy dekodowania na (audio, reszta). Audio jest kopiowane 1:1 z oryginału, więc
    jego błędy mogą być odziedziczone – sprawdzamy je osobno, porównując z oryginałem.
    „Last message repeated N times” nie ma znacznika strumienia – należy do poprzedniej linii."""
    audio, other = [], []
    prev: list[str] | None = None
    for line in lines:
        low = line.strip().lower()
        if not low:
            continue
        if REPEAT_RE.match(low):
            if prev is not None:  # powtórzenie poprzedniego błędu – ta sama kategoria
                prev.append(line)
            continue
        if any(n in low for n in TIMESTAMP_NOISE):
            prev = None
            continue
        is_audio = "aist#" in low or any(low.startswith(f"[{c} @") or f"dec:{c} @" in low or f"/{c} @" in low
                                         for c in AUDIO_DECODERS)
        prev = audio if is_audio else other
        prev.append(line)
    return audio, other


def source_audio_command(ffmpeg: str, path: str) -> list[str]:
    """Dekodowanie samego audio oryginału – żeby sprawdzić, czy błędy były tam już wcześniej."""
    return [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-max_error_rate", "1.0", "-i", path, "-map", "0:a?", "-vn",
            "-f", "null", "-", "-progress", "pipe:1", "-nostats"]


def summarize_decode_errors(lines: list[str]) -> str | None:
    """ffmpeg z -v error wypisuje wyłącznie błędy – poza szumem o znacznikach czasu każda linia to problem."""
    # "[NULL @ 0x55a4…] Błąd" → "Błąd" – adres w pamięci nic nie mówi
    useful = [re.sub(r"^\[[^\]]*@ 0x[0-9a-fA-F]+\]\s*", "", l.strip()) for l in lines
              if l.strip() and not any(n in l.lower() for n in TIMESTAMP_NOISE) and not REPEAT_RE.match(l)]
    if not useful:
        return None
    more = f" (+{len(useful) - 2} kolejnych)" if len(useful) > 2 else ""
    return "Błędy dekodowania: " + " | ".join(useful[:2])[:400] + more


def expected_codec(encoder: str) -> str:
    return "av1" if encoder.startswith("av1") or encoder == "libsvtav1" else "hevc"

