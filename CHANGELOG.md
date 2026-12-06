# Zmiany

## v0.2.0 – 2026-12-06

Kodowanie. Wyniki trafiają do `_gyvt_staging` w skanowanym folderze – oryginały nadal nie są ruszane.

- Nowa zakładka **Kolejka**: Start / Wstrzymaj po bieżącym / Przerwij bieżący, postęp z fps,
  szybkością i czasem do końca, szacowany czas całej kolejki, podsumowanie odzyskanego miejsca.
- Przycisk **Do kolejki** w Archiwum (dla zaznaczonych) i w szczegółach pliku; kolumna Status w tabeli.
- **Ustawienia kodowania**: enkoder (automatycznie = polecany z Diagnostyki albo wybór ręczny),
  jakość (Archiwalna / Zbalansowana / Oszczędna), niski priorytet procesu.
- Wynik: AV1/HEVC 10-bit w MKV, wszystkie ścieżki audio i napisy bez zmian (napisy z MP4 → SRT),
  metadane i rozdziały zachowane, VFR bez zmian, znaczniki koloru przepisane ze źródła,
  data modyfikacji jak w oryginale. Struktura folderów zachowana.
- Bezpieczeństwo: wynik powstaje jako `*.gyvt-part.mkv` i dostaje właściwą nazwę dopiero po sukcesie;
  przerwany plik jest kasowany i wraca do kolejki; po restarcie aplikacji kolejka czeka na Start.
- Sprawdzanie wolnego miejsca przed każdym plikiem; jeśli enkoder w ogóle nie startuje, kolejka się wstrzymuje.
- **Próbka 20 s**: koduje fragment ze środka nagrania – realny rozmiar zamiast szacunku (✓ w tabeli)
  i przyciski do odtworzenia tego samego fragmentu oryginału i po kompresji, żeby porównać jakość.

## v0.1.0 – 2026-12-06

Pierwsza wersja: tylko odczyt, niczego nie zmienia na dysku.

- Lokalny panel w przeglądarce uruchamiany z `start.bat`, aktualizacja przez `update.bat`.
- Skan folderu (rekurencyjnie, także NAS) z postępem, przerwaniem i pamięcią poprzednich wyników.
- Raport: rekomendacja dla każdego nagrania, szacowany rozmiar po AV1, HDR/VFR, ścieżki audio,
  filtry, sortowanie, szczegóły pliku, eksport CSV.
- Zaznaczanie plików do przyszłej kolejki kodowania.
- Diagnostyka: system, CPU/GPU, ffmpeg, próbny test każdego enkodera AV1/HEVC i rekomendowany enkoder.
- Ustawienia w `config.local.toml`, dane w `data/` – oba poza repo.
