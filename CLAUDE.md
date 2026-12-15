# GetYourVidTogether – kontekst projektu dla Claude

## O co chodzi
Własna aplikacja Wojciecha do porządkowania archiwum nagrań z gier (>4 TB `.mkv`/`.mp4`, częściowo
mocno nieskompresowane nagrania z OBS-a). Cel: przeskanować folder, ocenić co warto kompresować,
skompresować do AV1 do osobnego katalogu, zweryfikować i złożyć kompletne archiwum w katalogu obok.
Ma to być *jego* narzędzie, rozwijane krok po kroku – świadomie zamiast HandBrake/Tdarr.

- Użytkownik: Wojciech, komunikacja **po polsku**. Cały interfejs i komunikaty w aplikacji też po polsku.
- Platforma docelowa: **Windows**, jeden komputer. Pliki mogą leżeć na NAS-ie (TrueNAS) jako dysk sieciowy.
- Sprzęt: Intel i7-14700KF (28 wątków), **NVIDIA RTX 4070 SUPER** (av1_nvenc 10-bit działa, ~95 fps w krótkim teście; RTX 40 ma 2 enkodery NVENC), Windows 11, ffmpeg 9.1 (gyan.dev).
- Archiwum: m.in. `F:\Plays2023` – 3262 plików / 2 TB, głównie 2,5-minutowe klipy NVIDIA ShadowPlay (`*.DVR.mp4`, H.264 1080p60 15–35 Mb/s, 1 ścieżka AAC), podfoldery = gry. Test: 90-min nagranie 50 GB → 7 GB (av1_nvenc, Zbalansowana).

## Architektura (decyzje podjęte)
- Lokalny serwer **Python + FastAPI**, panel w przeglądarce na `http://127.0.0.1:8765`.
- Frontend: **czysty HTML/JS + Alpine.js** (vendored w `gyvt/static/vendor`). **Bez npm, bez kroku budowania.**
- Stan: **SQLite** w `data/gyvt.sqlite3`. Zmiany schematu tylko jako **nowe wpisy na końcu** `MIGRATIONS` w `gyvt/db.py` (nigdy nie edytuj istniejących).
- Środowisko: **uv** (`.python-version` = 3.12, `uv.lock` w repo). Uruchamianie: `start.bat` → `uv run python -m gyvt`. Aktualizacja: `update.bat` → `git pull --ff-only` + `uv sync`.
- Konfiguracja: `config.toml` (domyślne, w repo) + `config.local.toml` (użytkownika, w `.gitignore`). Dane w `data/` (w `.gitignore`).
- Ewentualny EXE w przyszłości: `pywebview` + PyInstaller na tym samym kodzie – bez przepisywania.

Moduły: `__main__.py` (start, otwarcie przeglądarki), `app.py` (API + statyczne), `scanner.py` (skan w tle, ThreadPool ffprobe),
`analyzer.py` (heurystyka bpp → rekomendacja), `diagnostics.py` (próbne kodowanie każdym enkoderem), `ffmpeg.py` (subprocess, parsowanie), `db.py`,
`encoding.py` (komenda ffmpeg: mapowanie ścieżek, jakość, enkodery, kolor; wybór MP4/MKV; folder docelowy i ścieżki wyników),
`encode_queue.py` (worker: kodowanie do `*.gyvt-part.<ext>` → weryfikacja → rename; próbki mają pierwszeństwo; zadania `verify` dla starszych wyników; reset po restarcie),
`verify.py` (sprawdzenie struktury: długość/ścieżki; komendy dekodowania pełne/szybkie),
`calibration.py` (mediana bpp z zakończonych encode/sample dla bieżącego enkodera+jakości per rozdzielczość, min. 5 → zastępuje tabelę w analyzer; przeliczane po kodowaniach i zmianie ustawień, zapis w settings.calibration),
`backup.py` (kopie zapasowe bazy do `backups/`, przywracanie przy starcie),
`filetimes.py` (daty z oryginału na wynik: modyfikacja + utworzenie na Windows, ISO dla creation_time),
`validate.py` (sprawdzenie udziału w tle: istnienie/rozmiar/data, opcjonalnie ffprobe; pliki nieznane i `.gyvt-part` w folderze docelowym; dopasowanie przemianowanych po rozmiarze; wynik w `settings["validation:<root_id>"]`; naprawy `relink`/`fix_dates` tylko ręcznie),
`extras.py` (pozostałe pliki nie-wideo i foldery udziału: `walk_share`/`plan` z tymi samymi regułami pomijania co skan; `ExtrasCopier` – kopiowanie w tle poza kolejką, bez nadpisywania, `.gyvt-part` → nazwa, daty z oryginału),
`archive.py` (stan pliku względem folderu docelowego: ready/copied/in_progress/to_copy/to_move/needs_verify/verify_failed/encode_failed/missing/pending; plan i raport CSV).
- Zadania w `jobs.kind`: `encode`, `sample`, `verify`, `copy` (oryginał bez zmian do archiwum), `move` (wynik z `_gyvt_staging` → folder docelowy; tylko z `_gyvt_staging`!).
- Wyniki: `<folder docelowy>/<podfoldery>/klip.mp4`. Folder docelowy per zeskanowany folder (`roots.output_dir`, NULL = domyślny obok: `<nazwa> (skompresowane)`, dla całego dysku `<dysk>\_gyvt_skompresowane`). Plik pod właściwą nazwą = zweryfikowany. v0.2 pisała do `<folder>/_gyvt_staging` – „Dokończ archiwum” (v0.4) przenosi je do folderu docelowego.

## Konwencje
- `<template x-if>` w Alpine musi mieć **dokładnie jeden** element główny – kolejne są po cichu pomijane (tak zniknął przycisk w v0.10.9). Kilka przycisków → owiń w `<span>`.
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
- **v0.3.0 – gotowe**: folder docelowy (zmiana w UI), MP4 domyślnie (fallback MKV gdy ścieżki się nie mieszczą, nazwy ścieżek audio jako handler_name), weryfikacja przed nadaniem nazwy (pełna/szybka) + weryfikacja wyników v0.2, filtr po folderze, stronicowanie listy zadań i odświeżanie tylko zmienionych plików (`/api/queue?since=`, `/api/files?ids=`).
- **v0.4.0 – gotowe**: zakładka Archiwum docelowe (plan, Dokończ archiwum: copy/move/verify, raport CSV), zakładka Nagrania z drzewem folderów (postęp „gotowe”), pasek zaznaczenia, Skąd → Dokąd w szczegółach (`/api/files/{id}/plan`). Po zakodowaniu pliku, który wcześniej trafił do archiwum jako kopia, kopia jest usuwana (tylko w folderze docelowym).
- **v0.5.0 – gotowe**: równoległe kodowania (sloty w `encode_queue.py`: każdy wątek ma `Slot` z własnym procesem/postępem, dostęp przez `self._current/_proc/_abort` = property na slot wątku; `db.claim_next_job` atomowo), ustawienie `parallel` (auto = 2 dla *_nvenc), `after_queue` (sleep/hibernate/shutdown, jednorazowo, 60 s na anulowanie, `/api/power/cancel`), kalibracja szacunków.
- **v0.5.1–0.5.2**: wersja w adresach CSS/JS + `Cache-Control: no-cache` dla /static (po aktualizacji przeglądarka brała stare pliki); ustawienie `name_suffix` (dopisek przed rozszerzeniem wyniku kompresji, np. `_av1`; walidacja `clean_suffix`, kopie „Nie warto” bez dopisku); układ Kolejki odporny na długie nazwy.
- **v0.5.3**: `-fps_mode vfr` zamiast passthrough (ShadowPlay ma czasem klatki z tym samym DTS → verify sypał „non monotonically increasing dts”); `verify.TIMESTAMP_NOISE` ignoruje komunikaty muxera o znacznikach czasu; `filetimes.py` – kopiowanie daty modyfikacji i utworzenia (Windows: SetFileTime przez ctypes) z oryginału na wynik + `creation_time` w metadanych; jednorazowa poprawka dat istniejących wyników (`settings.dates_fixed_v053`). Wojciech sortuje nagrania po dacie – daty muszą zgadzać się z oryginałem.
- **v0.5.4**: drzewo folderów – węzeł główny = zeskanowany folder, pełna hierarchia z liniami, rozwiń/zwiń, gotowe/wszystkie + pasek gotowe (zielony) / w kolejce (niebieski), podświetlenie rodziców, klikalna ścieżka nad tabelą, panel z regulowaną szerokością (localStorage). Wojciech skanuje m.in. `E:\Nagrania` z podfolderami typu „Nagrania z … / gra”.
- **v0.5.5**: weryfikacja rozdziela błędy dekodowania audio/obraz (`verify.split_decode_errors`); błędy audio porównywane z dekodowaniem audio oryginału (`source_audio_command`, faza `verify-source`) – odziedziczone przechodzą z uwagą w `jobs.notes_json` (pokazywana w UI), nowe → odrzucenie. Klipy ShadowPlay Wojciecha miewają uszkodzone AAC w oryginale. `/api/queue/retry-failed` + przycisk „Ponów wszystkie nieudane”.
- **v0.6.0**: zakładka Udziały (karty z `/api/shares` = `db.share_stats()`, dodawanie udziału), przełącznik aktywnego udziału na górnym pasku (localStorage `gyvt.root`), nagłówek udziału w Nagraniach; zakres „Dokończ archiwum” = cały udział albo podfolder (`folder` w `/api/archive/{id}`, complete, report.csv); `backup.py` – kopie gzip SQLite w `backups/` (start, co 6 h, ręczne; rotacja 10 automatycznych), przywracanie przez `data/restore_pending.sqlite3.gz` przy starcie (przed otwarciem bazy). Wojciech archiwizuje katalogi po kolei („udziały”) i chce kończyć je niezależnie.
- **v0.6.2**: „Dokończ archiwum…” na każdej karcie udziału (liczniki `to_copy`/`pending` w `share_stats`) + okno potwierdzenia z listą plików (`/api/archive/{id}/preview` = `archive.preview`), `expect_root` w complete (409 przy niezgodności); w UI usunięty zakres podfolderu (API `folder` zostaje). Wojciech chce kończyć archiwum per udział i mieć pewność, którego dotyczy kopiowanie.
- **v0.7.0**: „Sprawdź archiwum…” na karcie udziału (`/api/shares/{id}/validate`, `/api/validate/status|cancel`, `/api/shares/{id}/validation[/relink|/fix-dates]`), tryb szybki/dokładny, wynik na karcie. Wojciech ręcznie przemianował 4 wyniki (stąd „Wynik zniknął”) – „Przyjmij nowe nazwy” to rozwiązuje.
- **v0.8.0**: archiwum 1:1 – „Dokończ archiwum…” kopiuje też pliki nie-wideo i tworzy foldery (`include_extras` w complete, `/api/extras/status|cancel`, `extras` w preview), „Sprawdź archiwum” liczy je w `result.other`. U Wojciecha `G:\Gaming_GeneralArchive`: 2450 plików/75 folderów w oryginale vs 1888/65 w archiwum (różnica ~0,5 GB – prawdopodobnie zrzuty ekranu).
- **v0.9.0**: zakończone udziały – migracja v5 (`roots.closed_at/closed_json`), `/api/shares/{id}/close` (warunki: wszystkie nagrania ready/copied, ostatnia walidacja v0.8+ `ok_all` z `checked_at` z okna, brak aktywności po niej) i `/reopen`; snapshot pozostałych plików w `closed_json.extras` (walidacja zakończonego udziału używa go zamiast skanu oryginałów); blokady skanu/kolejki/complete dla zakończonych; `originals_left` na karcie. Wojciech usuwa oryginały po zakończeniu (kopia w chmurze tymczasowo) – skompresowane archiwum staje się „oryginałem”. Pierwszy zakończony: `G:\Gaming_GeneralArchive`.
- **v0.9.1**: Kolejka – przełącznik wszystkie udziały / bieżący (`/api/queue?root_id=` → `list_jobs(root_id)`, `scope_stats` = `queue_stats(root_id)` + `work_total`; `queued_total_all` dla odznaki), `root_id` w bieżących zadaniach, znaczki udziałów (`.share-tag`), localStorage `gyvt.queueScope`. Uwaga: klasa `.seg` jest zajęta przez filtry w Nagraniach – przełącznik ma `.scope-seg`.
- **v0.9.2**: podsumowanie w Udziałach – `/api/stats/overview` = `db.overview_stats()` (najnowsze zadanie na plik przez `LIST_JOINS`; czas: suma `finished_at-started_at` zakończonych encode + „na zegarku” jako suma scalonych przedziałów; uwaga na NULL-e w `NOT (j.status=...)` – używaj COALESCE).
- **v0.9.3**: uszkodzone oryginały – `-max_error_rate 1.0` w `build_command` (bez tego ffmpeg ≥7 kończy kodem 69 przy >2/3 nieczytelnych klatek; sprawdzone na ffmpeg 9.0.2) + uwaga z licznikiem `RunResult.video_decode_errors` (`DAMAGED_VIDEO_MIN`); naprawa dźwięku (`encoding.audio_repair_command`, `_repair_audio`, faza `audio-repair`): gdy weryfikacja wykryje uszkodzenia AAC odziedziczone z oryginału → obraz copy + audio z oryginału → AAC, ponowna weryfikacja bez tolerancji. Decyzja Wojciecha: uszkodzone pliki kodować do czystego pliku (kompatybilność z edytorami), kopia bez zmian tylko jako alternatywa. `diagnostics._explain_error` pomija szum dekodera i ogólniki; migracja v6 `jobs.log_tail` (`/api/queue/jobs/{id}/log`, przycisk Log); `kind=copy` w `/api/queue/add`, `/api/queue/copy-failed`; `retry_failed`/`share_stats.problems` pomijają skopiowane. Test lokalny: `pip install --target … imageio-ffmpeg` daje ffmpeg 9.x, ścieżka w `config.local.toml`.
- **v0.9.4**: kolejka „tylko ten udział” – `EncodeQueue._focus` (`start(root_id)`, `/api/queue/start?root_id=`, `status.focus_root`), `db.next_job/claim_next_job(root_id)` (próbki zawsze globalnie), `_check_finished` per focus. Wojciech woli kodować udział po udziale (kontrola), nie jedną wspólną kolejkę.
- **v0.9.5**: `verify.split_decode_errors` – „Last message repeated N times” (`REPEAT_RE`) przypisywane do kategorii poprzedniej linii (bez poprzedniej – pomijane); wcześniej trafiało do „obraz” i odrzucało plik z uszkodzonym AAC.
- **v0.10.0**: dodatkowe stanowisko CPU – `Slot(cpu=True)` (`CPU_SLOT_INDEX`, `CPU_ENCODER = libsvtav1`), ustawienie `cpu_extra` (także w `SettingsRequest`!), aktywne gdy `cpu_extra_state()` (główny enkoder ≠ libsvtav1, SVT-AV1 działa); claim tylko `kind=encode`, bez próbek (`next_job(kinds, with_samples)`); `job_encoder` w `LIST_COLUMNS`, znaczek `.cpu-tag`, `overview.encoded_cpu`. Pomysł Wojciecha: i7-14700KF przy NVENC ma ~20% obciążenia.
- **v0.10.1**: ustawienie `all_cores` (domyślnie True, w `SettingsRequest`; checkbox tylko gdy `status.platform == 'win32'`) → `ffmpeg.popen(all_cores=True)` → `_disable_power_throttling` (`SetProcessInformation(ProcessPowerThrottling=4, EXECUTION_SPEED, state=0)`). U Wojciecha SVT-AV1 chodził tylko na rdzeniach E mimo wyłączonego niskiego priorytetu (CREATE_NO_WINDOW → Windows uznaje proces za tło → EcoQoS). Nieprzetestowane na Windows w chmurze – do potwierdzenia u Wojciecha. Pierwszy pomiar CPU-slotu: SVT-AV1 ~36 fps (0,65×) na rdzeniach E obok 2× NVENC ~130–146 fps.
- **v0.10.2**: `encoding.color_lock_filter` – `-vf setparams=…` z kolorami z nagłówka oryginału (`_SANE_COLOR`, reszta = unknown) na początku łańcucha filtrów; przyczyna u Wojciecha potwierdzona logiem: uszkodzona klatka z trc `log316` → swscale „Unsupported input” (ENOTSUP, Windows -129) → kodowanie pada (odtworzone lokalnie na ffmpeg 9.0.2 zmianą `transfer=log316` w x264). `_color_args` też tylko rozsądne wartości. Dodatkowo zmienna rozdzielczość: `RunResult.reconfig`, druga próba z `fixed_size` (`size_for_changing_resolution`). Komunikaty w `_explain_error` dla obu; podpowiedź „Brak obsługi 10-bit” zawężona.
- **v0.10.3**: `-noautorotate` przed `-i` w `build_command` – uszkodzone SEI/display matrix w połowie klipu → ffmpeg wstawiał rotate/transpose („Failed to configure output pad on rotate” u Wojciecha, CS2 2025) albo zmieniał wymiary (transpose 1280×720→720×1280; odtworzone przez `h264_metadata=display_orientation=insert:rotate=90`). Druga próba z v0.10.2 nie działała: „Reconfiguring filter graph…” jest na poziomie info, a kodujemy z `-v error` – `RECONFIG_RE` łapie teraz też „Error reinitializing filters”.
- **v0.10.4**: wynik sprawdzenia udziału oznaczany jako nieaktualny (`db.changed_since(root_id, checked_at)` → `changed_file_ids`, pasek + `.changed-tag` w oknie); `claim_next_job` nie bierze zadania pliku, którego zadanie tego samego rodzaju już trwa. U Wojciecha w `F:\Plays2023` 2 pliki „Inny rozmiar niż zapisany” nie znikały po „Koduj ponownie” (prawdopodobnie stary wynik sprawdzenia albo dwa kodowania jednego pliku naraz).
- **v0.10.5**: wyniki większe od oryginału (BF6 w `G:\Plays2025`: 42,3 → 44,7 GB) – `encoding.rate_cap_args` (`-maxrate` = 0,8 × bitrate wideo oryginału, bufor 2 s, pomijane > 100 Mb/s – limit SVT-AV1), bezpiecznik `NO_GAIN_RATIO = 0.9` w `_encode` (wynik odrzucony, zadanie `cancelled` z `NO_GAIN_PREFIX`, kopia oryginału), naprawa gotowych `/api/shares/{id}/no-gain` (`db.no_gain_files`, `NO_GAIN_SQL`, `share_stats.no_gain`), kopia oryginału zastępuje wynik (`_superseded_encode`/`_drop_superseded_encode`, usuwa tylko w folderze docelowym, po udanej kopii). Statystyki: ujemne na czerwono, tylko ostatnie kodowanie.
- **v0.10.6**: „Error while opening encoder” nie wstrzymuje już kolejki od razu – `diagnostics.encoder_works` (30 klatek testsrc2); działa → błąd tylko pliku. `TOO_SMALL_RE` („Frame dimensions are less than the minimum”, uszkodzony klip CS2 u Wojciecha) → druga próba z `fixed_size` z nagłówka (gdy nagłówek ≥ 144 px) + komunikat w `_explain_error`. `add_jobs(encode)` bez force pomija „Bez zysku” z gotową kopią; `notify_added` czyści komunikat „ok”. `queue_stats.queued_other` (copy/move/verify w kolejce) → `queueStats().queued` w UI – wcześniej same kopie dawały „Kolejka pusta” i wyszarzony Start.
- **v0.10.7**: stan `copy_failed` w `archive.STATES/classify` (ostatnia kopia `failed`) + powód w `examples` (też `job_error` przy encode/verify_failed), przycisk „Skopiuj ponownie” (copy, force). U Wojciecha pętla na uszkodzonym klipie CS2 w `G:\Plays2025`: „Skopiuj bez zmian” → nadal „Kodowanie nieudane”. `enqueue` w UI nie odfiltrowuje `probe_ok` dla copy i pokazuje komunikat przy pustej liście; `enqueueState` doczytuje pliki; `add_jobs(copy)` pozwala ponowić gotową kopię, której pliku już nie ma. v0.10.8: `archive.preview.attention` obejmuje też `copy_failed` i `needs_verify`. v0.10.9: `db.forget_missing_originals` + `/api/shares/{id}/forget-missing` + przycisk „Usuń z listy (brak oryginału)” przy copy_failed z „Plik źródłowy nie istnieje” (Wojciech usunął uszkodzony klip CS2, lista dalej miała 680); v0.10.10: przycisk owinięty w `<span class="btn-row">` (x-if z dwoma elementami) + przegląd: `share_stats` = kategorie `classify` (copy_failed w problems, COALESCE, `to_verify`), „Skopiuj ponownie” w oknie sprawdzenia (`checkRecopy`, `db.wrote_path` – nadpisanie tylko własnej kopii), `tools/check_ui.py`, `tools/ui_smoke.py`.
- **v0.11.0**: wyniki ze śmieciami zamiast obrazu (klip CS2 2025.10.14 22.46.24 z `G:\Plays2025`: pierwsze ~40 s = losowe bajty z poprawnymi długościami NAL; część bajtów parsowana jako SPS/PPS nadpisywała nagłówki z avcC → cała reszta pliku zepsuta przy dekodowaniu sekwencyjnym; przy `-ss` czysto). `encoding.param_set_types`/`PARAMSET_ERR_RE`, `build_command(strip_param_sets=True)` → `-bsf:v filter_units=remove_types=7|8` przed `-i` (tylko MP4/MOV); `RunResult.fake_headers`; `visual.compare` (5 punktów, ±1 s, 64×36, korelacja, zły < 0,6, plik zły przy ≥ 2 złych punktach); `_visual_check` w `_encode` po każdym kodowaniu (faza `visual`), niezgodny → próba bez nagłówków → `VISUAL_FAIL_PREFIX` + kopia oryginału; `validate` tryb `visual` (problem `visual`, `suspects` dla udziałów bez oryginałów – po notatce „uszkodzone klatki obrazu”), UI: tryb „Obraz”, „Zastąp oryginałami” (`checkUseOriginals`).
- Pomiar u Wojciecha (v0.5, 2 kodowania naraz, klipy CS:GO 1080p60): ok. 122–127 fps i ~2,1× czasu rzeczywistego na każde z dwóch kodowań.
- Pomiar u Wojciecha (v0.2, 1 kodowanie): 90-min nagranie 50 GB → 7 GB w ok. 23 min (≈3,9× czasu rzeczywistego, av1_nvenc).
- Uwagi Wojciecha do UX: przy 3 tys. plików jedna lista jest ciężka – rozwijać UI w stronę drzewa folderów i wyraźnego „skąd → dokąd”, żeby przy operacjach na plikach się nie pogubić.

## Plan (uzgodnione założenia)
- ~~**v0.2 – kodowanie**~~ (zrobione): kolejka zaznaczonych plików → `_gyvt_staging/` (ta sama struktura folderów). Jeden worker, postęp z `-progress pipe:1`, fps/ETA, wznawianie po restarcie, anulowanie. Wybór enkodera (domyślnie polecany z diagnostyki) i jakości. Próbne kodowanie fragmentu (~20 s) dla realnego rozmiaru.
- ~~**v0.3 – weryfikacja**~~ (zrobione, VMAF jeszcze nie).
- ~~**v0.4 – „Ready to go” + UX**~~ (zrobione). **Oryginały zostają nietknięte** – usuwa je użytkownik sam.
- ~~v0.5: 2 równoległe kodowania, kalibracja, akcja po kolejce~~ (zrobione).
- Dalej: harmonogram (np. tylko w nocy / gdy nie grasz), VMAF, EXE + ikona w zasobniku.

Domyślne ustawienia kodowania (do potwierdzenia testami):
- AV1: `libsvtav1 -preset 5..6 -crf ~30` (1080p ~28–30, 1440p/4K ~30–34), `-svtav1-params tune=0:film-grain=0`; GPU: `av1_nvenc -preset p7 -tune hq -rc vbr -cq ~30 -b:v 0 -multipass fullres`.
- Wyjście **10-bit** (`yuv420p10le` / `p010le`), kontener **MP4** (decyzja Wojciecha; MKV jako opcja/fallback).
- `-map 0` (wszystkie ścieżki – OBS nagrywa kilka ścieżek audio), audio i napisy `copy`.
- Zachować metadane HDR, przy VFR nie wymuszać stałego fps (`-fps_mode passthrough`).

## Testowanie
Brak prawdziwych nagrań w repo – generuj testowe przez ffmpeg `lavfi`, np.:
```
ffmpeg -f lavfi -i testsrc2=size=1920x1080:rate=60:duration=5 -f lavfi -i sine=duration=5 -f lavfi -i sine=frequency=880:duration=5 -map 0 -map 1 -map 2 -c:v libx264 -crf 4 -c:a aac "boss – Dziki Gon.mkv"
```
Warto mieć: wysoki bitrate H.264 z 2 ścieżkami audio, umiarkowany H.264 (~12 Mb/s), HEVC, gotowy AV1, bezstratny `utvideo`, uszkodzony plik (losowe bajty), nazwy z polskimi znakami, podfoldery.
Szybki test API: `uv run python -m gyvt` z `open_browser = false` w `config.local.toml`, potem `curl` po `/api/...`.
**Przed każdym wydaniem** (wcześniej testy szły tylko przez API i gubiły się błędy widoczne w panelu):
- `uv run python tools/check_ui.py` – musi dać „OK”.
- Serwer z danymi testowymi + `uv run --with playwright python tools/ui_smoke.py /usr/bin/google-chrome` – bez błędów JS/HTTP;
  przy zmianach w UI obejrzyj zrzuty `ui_smoke_*.png` i sprawdź, czy nowe przyciski są widoczne.
- Nowy stan pliku / rodzaj zadania / status → przejrzyj **wszystkie** miejsca z listami stanów: `archive.STATES/classify/preview/output_size`,
  `db.share_stats` (te same kategorie co classify!), `db.queue_stats`, `validate._validate`, `app.js` (`jobLabel`, `completeSummary`, `checkGroup`), szablony w `index.html`.

## Git
- Wersje rozwijane na gałęziach (np. `claude/v0.3`) i wpuszczane do `main` przez pull request (PR przez REST: `gh api repos/Wojtex28/GetYourVidTogether/pulls`); merge robi Wojciech albo Claude na jego prośbę, potem `update.bat`.
- Commituj/pushuj tylko gdy użytkownik o to prosi lub gdy to uzgodniony krok wydania wersji.
