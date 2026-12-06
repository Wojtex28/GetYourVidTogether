"""Kalibracja szacunków na podstawie Twoich prawdziwych wyników.

Tabela bpp w config.toml to ostrożny punkt startowy. Gdy kolejka zakoduje już trochę plików
(albo zrobisz próbki), wiemy, ile bitów na piksel realnie wychodzi z Twoim enkoderem i jakością
dla danej rozdzielczości. Mediana z tych wyników zastępuje wartość z tabeli w szacunkach
i rekomendacjach (Kompresuj / Do rozważenia / Nie warto).
"""

from __future__ import annotations

import json
import statistics
import time
from typing import Any

MIN_SAMPLES = 5      # tyle wyników w danej rozdzielczości, zanim zaufamy kalibracji
MAX_SAMPLES = 200    # ostatnie N wyników na rozdzielczość


def bucket(height: int) -> str:
    for limit in ("720", "1080", "1440", "2160"):
        if height <= int(limit):
            return limit
    return "max"


def observed_bpp(out_size: int, media_duration: float, info: dict) -> float | None:
    """Ile bitów na piksel na klatkę zajęło WIDEO w wyniku (audio jest kopiowane, więc je odejmujemy)."""
    w, h, fps = info.get("width"), info.get("height"), info.get("fps")
    if not (w and h and fps and media_duration and out_size):
        return None
    audio_bps = 0.0
    total, video = info.get("total_bitrate"), info.get("video_bitrate")
    if total and video and not info.get("video_bitrate_estimated"):
        audio_bps = max(0.0, total - video)
    else:
        audio_bps = sum((a.get("bitrate") or 160_000) for a in info.get("audio") or [])
    video_bits = out_size * 8 - audio_bps * media_duration
    if video_bits <= 0:
        return None
    return video_bits / (w * h * fps * media_duration)


def compute(rows: list[dict], encoder: str, quality: str) -> dict[str, Any]:
    """rows: zakończone zadania (encode/sample) z out_size, media_duration i info pliku."""
    per_bucket: dict[str, list[float]] = {}
    for r in rows:
        info = r["info"]
        bpp = observed_bpp(r["out_size"], r["media_duration"], info)
        if bpp is None or bpp > 1.0:  # odrzuć oczywiste anomalie
            continue
        values = per_bucket.setdefault(bucket(int(info.get("height") or 0)), [])
        if len(values) < MAX_SAMPLES:
            values.append(bpp)
    buckets = {
        b: {"bpp": statistics.median(v), "n": len(v)}
        for b, v in per_bucket.items() if len(v) >= MIN_SAMPLES
    }
    return {"encoder": encoder, "quality": quality, "buckets": buckets,
            "counts": {b: len(v) for b, v in per_bucket.items()}, "updated": time.time()}


def rows_from_db(db: Any, encoder: str, quality: str) -> list[dict]:
    with db._lock:
        rows = db._conn.execute(
            """SELECT j.out_size, j.media_duration, f.info_json FROM jobs j JOIN files f ON f.id = j.file_id
               WHERE j.status = 'done' AND j.encoder = ? AND j.quality = ?
                 AND ((j.kind = 'encode' AND j.verify_status = 'passed') OR j.kind = 'sample')
                 AND j.out_size > 0 AND j.media_duration > 0 AND f.info_json IS NOT NULL
               ORDER BY j.finished_at DESC LIMIT 2000""", (encoder, quality)).fetchall()
    return [{"out_size": r[0], "media_duration": r[1], "info": json.loads(r[2])} for r in rows]
