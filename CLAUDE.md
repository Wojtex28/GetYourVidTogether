# GetYourVidTogether – kontekst projektu dla Claude

## O co chodzi
Własna aplikacja Wojciecha do porządkowania archiwum nagrań z gier (>4 TB `.mkv`/`.mp4`, częściowo
mocno nieskompresowane nagrania z OBS-a). Cel: przeskanować folder, ocenić co warto kompresować,
skompresować do AV1 do osobnego katalogu, zweryfikować i złożyć kompletne archiwum w katalogu obok.
Ma to być *jego* narzędzie, rozwijane krok po kroku – świadomie zamiast HandBrake/Tdarr.

- Użytkownik: Wojciech, komunikacja **po polsku**. Cały interfejs i komunikaty w aplikacji też po polsku.
- Platforma docelowa: **Windows**, jeden komputer. Pliki mogą leżeć na NAS-ie (TrueNAS) jako dysk sieciowy.
- Sprzęt (CPU/GPU) jeszcze nieznany – aplikacja ma wykrywać enkodery sama (zakładka Diagnostyka).

## Architektura (decyzje podjęte)
- Lokalny serwer **Python + FastAPI**, panel w przeglądarce na `http://127.0.0.1:8765`.
- Frontend: **czysty HTML/JS + Alpine.js** (vendored w `gyvt/static/vendor`). **Bez npm, bez kroku budowania.**
- Stan: **SQLite** w `data/gyvt.sqlite3`. Zmiany schematu tylko jako **nowe wpisy na końcu** `MIGRATIONS` w `gyvt/db.py` (nigdy nie edytuj istniejących).
- Środowisko: **uv** (`.python-version` = 3.12, `uv.lock` w repo). Uruchamianie: `start.bat` → `uv run python -m gyvt`. Aktualizacja: `update.bat` → `git pull --ff-only` + `uv sync`.
- Konfiguracja: `config.toml` (domyślne, w repo) + `config.local.toml` (użytkownika, w `.gitignore`). Dane w `data/` (w `.gitignore`).
- Ewentualny EXE w przyszłości: `pywebview` + PyInstaller na tym samym kodzie – bez przepisywania.

Moduły: `__main__.py` (start, otwarcie przeglądarki), `app.py` (API + statyczne), `scanner.py` (skan w tle, ThreadPool ffprobe),
`analyzer.py` (heurystyka bpp → rekomendacja), `diagnostics.py` (próbne kodowanie każdym enkoderem), `ffmpeg.py` (subprocess, parsowanie), `db.py`,
`encoding.py` (budowanie komendy ffmpeg: mapowanie ścieżek, jakość, enkodery, kolor, ścieżki w `_gyvt_staging`),
`encode_queue.py` (worker kolejki: próbki mają pierwszeństwo, `*.gyvt-part.mkv` → rename po sukcesie, reset po restarcie).

## Konwencje
- Procesy potomne zawsze przez `ffmpeg.run()` (ukrywa okno konsoli na Windows, UTF-8). ffmpeg/ffprobe wywołuj listą argumentów, nigdy przez shell.
- Pliki `.bat`: tylko ASCII (bez polskich znaków), końce linii CRLF wymusza `.gitattributes`.
- Ścieżki Windows z polskimi znakami i `\\NAS\share` muszą działać.
- **Nigdy nie modyfikuj ani nie usuwaj oryginalnych nagrań.** Wyniki tylko do osobnych katalogów.
- Nowa wersja = wpis w `CHANGELOG.md` + podbicie `__version__` w `gyvt/__init__.py` i `version` w `pyproject.toml`.

## Status
- **v0.1.0 – gotowe**: skan folderu (z pamięcią poprzednich wyników), raport z rekomendacjami (Kompresuj / Do rozważenia / Nie warto / Błąd),
  szacowany rozmiar po AV1, flagi HDR/VFR, ścieżki audio, filtry, sortowanie, szczegóły, eksport CSV, zaznaczanie plików, diagnostyka enkoderów.
- v0.1 przetestowana przez Wojciecha na jego PC – instalacja i uruchomienie działają.
- **v0.2.0 – gotowe**: kolejka kodowania (Start/Wstrzymaj/Przerwij, postęp, ETA), ustawienia enkodera/jakości/priorytetu
  (tabela `settings`), zadania w tabeli `jobs`, próbki 20 s z porównaniem oryginał/po kompresji, kolumna Status w Archiwum.
  Przetestowane w chmurze tylko na libsvtav1 (brak GPU) – NVENC/AMF/QSV czekają na test u Wojciecha.
- Nadal przyda się: wynik Diagnostyki z jego PC i CSV z prawdziwego skanu – do dostrojenia progów `[analysis]` i jakości.

## Plan (uzgodnione założenia)
- ~~**v0.2 – kodowanie**~~ (zrobione): kolejka zaznaczonych plików → `_gyvt_staging/` (ta sama struktura folderów). Jeden worker, postęp z `-progress pipe:1`, fps/ETA, wznawianie po restarcie, anulowanie. Wybór enkodera (domyślnie polecany z diagnostyki) i jakości. Próbne kodowanie fragmentu (~20 s) dla realnego rozmiaru.
- **v0.3 – weryfikacja**: czas trwania zgodny (tolerancja ~1 s), ta sama liczba/rodzaj ścieżek, pełne zdekodowanie `ffmpeg -v error -i out -f null -` bez błędów, opcjonalnie VMAF na próbkach. Plik nie przechodzi → status błąd, nie trafia dalej.
- **v0.4 – „Ready to go”**: kopiowanie do katalogu docelowego obok (`_gyvt_output/` lub wskazany), z zachowaniem struktury folderów i dat (mtime). **Pliki, których nie warto kompresować, kopiowane jako oryginał**, żeby archiwum było kompletne. **Oryginały zostają nietknięte** – usuwa je użytkownik sam.

Domyślne ustawienia kodowania (do potwierdzenia testami):
- AV1: `libsvtav1 -preset 5..6 -crf ~30` (1080p ~28–30, 1440p/4K ~30–34), `-svtav1-params tune=0:film-grain=0`; GPU: `av1_nvenc -preset p7 -tune hq -rc vbr -cq ~30 -b:v 0 -multipass fullres`.
- Wyjście **10-bit** (`yuv420p10le` / `p010le`), kontener **MKV**.
- `-map 0` (wszystkie ścieżki – OBS nagrywa kilka ścieżek audio), audio i napisy `copy`.
- Zachować metadane HDR, przy VFR nie wymuszać stałego fps (`-fps_mode passthrough`).

## Testowanie
Brak prawdziwych nagrań w repo – generuj testowe przez ffmpeg `lavfi`, np.:
```
ffmpeg -f lavfi -i testsrc2=size=1920x1080:rate=60:duration=5 -f lavfi -i sine=duration=5 -f lavfi -i sine=frequency=880:duration=5 -map 0 -map 1 -map 2 -c:v libx264 -crf 4 -c:a aac "boss – Dziki Gon.mkv"
```
Warto mieć: wysoki bitrate H.264 z 2 ścieżkami audio, umiarkowany H.264 (~12 Mb/s), HEVC, gotowy AV1, bezstratny `utvideo`, uszkodzony plik (losowe bajty), nazwy z polskimi znakami, podfoldery.
Szybki test API: `uv run python -m gyvt` z `open_browser = false` w `config.local.toml`, potem `curl` po `/api/...`.

## Git
- Wersje rozwijane na gałęziach (np. `claude/v0.2`) i wpuszczane do `main` przez pull request; Wojciech robi Merge, potem `update.bat`.
- Commituj/pushuj tylko gdy użytkownik o to prosi lub gdy to uzgodniony krok wydania wersji.
