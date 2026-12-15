"""Porównanie obrazu wyniku z oryginałem – czy po kompresji widać to samo nagranie.

Weryfikacja struktury (długość, ścieżki, dekodowanie bez błędów) nie wykryje wyniku, który jest poprawnym
plikiem AV1, ale ze „śmieciami” zamiast obrazu. Tak było u Wojciecha: uszkodzony początek klipu ShadowPlay
zawierał losowe bajty, które dekoder brał za nagłówki strumienia (SPS/PPS) – nadpisywały prawdziwe i cała dalsza,
w oryginale czysta, część dekodowała się jako śmieci.

Metoda: w kilku miejscach nagrania bierzemy jedną klatkę wyniku i klatki oryginału z okna ±1 s (znaczniki czasu
po kodowaniu bywają przesunięte o ułamek sekundy), zmniejszone do 64×36 w skali szarości, i liczymy najlepszą
korelację. Dobry wynik: ~0,95–1,0. Śmieci: ~0,0–0,3. Oryginał dekodujemy od punktu przewinięcia, więc jego
fałszywe nagłówki z początku pliku nie psują porównania.
"""
from __future__ import annotations

import math

from .ffmpeg import run_bytes

W, H = 64, 36
BAD_SCORE = 0.6       # klatka poniżej tego progu = obraz nie pasuje do oryginału
WINDOW = 1.0          # ±sekundy szukania pasującej klatki oryginału


def _frames(ffmpeg: str, path: str, start: float, duration: float | None, count: int | None) -> list[bytes]:
    args = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-ss", f"{max(0.0, start):.3f}", "-i", path,
            "-map", "0:v:0", "-an", "-sn"]
    if count:
        args += ["-frames:v", str(count)]
    if duration:
        args += ["-t", f"{duration:.3f}"]
    args += ["-vf", f"scale={W}:{H}:flags=area,format=gray", "-f", "rawvideo", "-"]
    try:
        raw = run_bytes(args, timeout=120).stdout or b""
    except Exception:
        return []
    n = W * H
    return [raw[i:i + n] for i in range(0, len(raw) - n + 1, n)]


def _corr(a: bytes, b: bytes) -> float:
    n = len(a)
    ma = sum(a) / n
    mb = sum(b) / n
    va = vb = cov = 0.0
    for x, y in zip(a, b):
        dx = x - ma
        dy = y - mb
        va += dx * dx
        vb += dy * dy
        cov += dx * dy
    if va < n or vb < n:  # prawie jednolita klatka (np. czarna) – porównaj samą jasność
        return 1.0 if abs(ma - mb) < 12 else 0.0
    return cov / math.sqrt(va * vb)


def points_for(duration: float, count: int = 5) -> list[float]:
    if duration <= 0:
        return []
    if duration < 4:
        return [duration / 2]
    return [duration * (0.1 + 0.8 * k / (count - 1)) for k in range(count)]


def compare(ffmpeg: str, source: str, output: str, duration: float, count: int = 5) -> dict:
    """{"ok": bool, "scores": [..], "bad": n, "checked": n}. Punkty bez klatek (np. nieczytelny fragment
    oryginału) są pomijane. Wynik jest zły, gdy ≥ 2 punkty nie pasują (albo 1, gdy sprawdzono najwyżej 2)."""
    scores: list[float | None] = []
    for t in points_for(duration, count):
        out = _frames(ffmpeg, output, t, None, 1)
        src = _frames(ffmpeg, source, t - WINDOW, 2 * WINDOW, None)
        if not out or not src:
            scores.append(None)
            continue
        scores.append(max(_corr(out[0], s) for s in src))
    valid = [s for s in scores if s is not None]
    bad = sum(1 for s in valid if s < BAD_SCORE)
    ok = not (bad >= 2 or (valid and len(valid) <= 2 and bad >= 1))
    return {"ok": ok, "scores": [None if s is None else round(s, 3) for s in scores], "bad": bad,
            "checked": len(valid)}


def describe(res: dict) -> str:
    sc = ", ".join("–" if s is None else f"{s:.2f}" for s in res.get("scores", []))
    return f"zgodność klatek z oryginałem: {sc}"
