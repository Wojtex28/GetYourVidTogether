# Zmiany

## v0.1.0 – 2026-12-06

Pierwsza wersja: tylko odczyt, niczego nie zmienia na dysku.

- Lokalny panel w przeglądarce uruchamiany z `start.bat`, aktualizacja przez `update.bat`.
- Skan folderu (rekurencyjnie, także NAS) z postępem, przerwaniem i pamięcią poprzednich wyników.
- Raport: rekomendacja dla każdego nagrania, szacowany rozmiar po AV1, HDR/VFR, ścieżki audio,
  filtry, sortowanie, szczegóły pliku, eksport CSV.
- Zaznaczanie plików do przyszłej kolejki kodowania.
- Diagnostyka: system, CPU/GPU, ffmpeg, próbny test każdego enkodera AV1/HEVC i rekomendowany enkoder.
- Ustawienia w `config.local.toml`, dane w `data/` – oba poza repo.
