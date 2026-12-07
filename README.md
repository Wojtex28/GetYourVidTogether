# GetYourVidTogether

Lokalna aplikacja do porządkowania archiwum nagrań z gier. Skanuje folder, ocenia każde nagranie
i (w kolejnych wersjach) kompresuje do AV1, weryfikuje wynik i składa gotowe archiwum obok oryginału.

Działa w całości na Twoim komputerze: mały serwer w Pythonie + panel w przeglądarce
(`http://127.0.0.1:8765`). Nic nie jest wysyłane do internetu.

> **Oryginały nigdy nie są modyfikowane ani usuwane.** Skan i diagnostyka tylko czytają pliki,
> a wyniki kompresji trafiają do osobnego folderu docelowego (domyślnie obok, np. `F:\Plays2023 (skompresowane)`).

## Instalacja (raz)

W PowerShellu:

```powershell
winget install Git.Git
winget install astral-sh.uv
winget install Gyan.FFmpeg
```

Zamknij i otwórz PowerShell ponownie (żeby zobaczył nowe programy), potem:

```powershell
cd C:\Tools            # albo dowolny folder na aplikację
git clone https://github.com/Wojtex28/GetYourVidTogether.git
```

Jeśli repo jest prywatne, przy pierwszym klonowaniu Git otworzy przeglądarkę z logowaniem do GitHuba.

## Uruchamianie

Dwuklik w **`start.bat`**. Za pierwszym razem `uv` sam pobierze Pythona i biblioteki (chwilę to trwa),
potem otworzy się karta przeglądarki z panelem. Zamknięcie czarnego okna wyłącza aplikację.

## Aktualizacja

Dwuklik w **`update.bat`** (robi `git pull` + `uv sync`), potem `start.bat`.
Twoje ustawienia i wyniki skanów są poza repo, więc aktualizacja ich nie ruszy.

Jak powstają nowe wersje: każda trafia na osobną gałąź `claude/vX.Y` jako pull request do `main`.
Klikasz **Merge** na GitHubie, potem `update.bat` – i testujesz.

Powrót do starszej wersji: `git log --oneline` pokaże listę zmian, `git checkout <hash>` cofa,
`git checkout main` wraca do najnowszej.

## Ustawienia

- `config.toml` – wartości domyślne (nie edytuj, nadpisze się przy aktualizacji),
- `config.local.toml` – **Twoje** zmiany; skopiuj `config.local.example.toml` i wpisz tylko to, co chcesz zmienić,
- `data/` – baza wyników (`gyvt.sqlite3`), log (`gyvt.log`) i ostatnia diagnostyka.

## Udziały

Udział to folder z nagraniami (np. `G:\Gaming_GeneralArchive`), który skanujesz i archiwizujesz jako całość.
Zakładka **Udziały** pokazuje wszystkie z postępem; tam też dodajesz nowe. Aktywny udział wybierasz przełącznikiem
na górnym pasku – Nagrania i Archiwum docelowe zawsze dotyczą właśnie jego. „Dokończ archiwum” możesz zrobić
dla całego udziału albo tylko dla wybranego podfolderu.

## Gdzie jest stan aplikacji i kopie zapasowe

Wszystko, co aplikacja wie (udziały, wyniki skanów, kolejka, ustawienia), jest w `data\gyvt.sqlite3`.
Kopie trafiają do `backups\` obok programu: przy starcie, co 6 godzin i na żądanie
(Diagnostyka → Kopie zapasowe). Przywracanie: wybierz kopię → zamknij aplikację → `start.bat`.

## Kodowanie

1. W **Nagraniach** wybierz zeskanowany folder. Pod listą folderów widać, **gdzie trafią wyniki** –
   domyślnie folder obok z dopiskiem „(skompresowane)”; możesz go zmienić przyciskiem **Zmień…**.
2. Wybierz folder w drzewie po lewej, zaznacz pliki i kliknij **Do kolejki kompresji** na pasku na dole.
3. Nie jesteś pewien jakości? W szczegółach pliku kliknij **Zrób próbkę** – zakoduje 20 s ze środka
   nagrania i pozwoli odtworzyć ten sam fragment oryginału i po kompresji.
4. W zakładce **Kolejka** wybierz enkoder, jakość, format i tryb weryfikacji, potem **Start**.

Każdy plik przechodzi: **kodowanie → weryfikacja → nadanie właściwej nazwy**. W trakcie plik nazywa się
`klip.gyvt-part.mp4`; jeśli weryfikacja się nie uda, plik roboczy jest kasowany, a zadanie dostaje status
błędu z powodem. Zamknięcie aplikacji w trakcie jest bezpieczne – plik wróci do kolejki (kliknij Start).

| Jakość | AV1 CRF/CQ (1080p / 1440p / 4K) | Do czego |
|---|---|---|
| Archiwalna | 26 / 28 / 30 | Gdy liczy się każdy detal |
| Zbalansowana | 29 / 31 / 33 | Domyślna – bez widocznych różnic przy normalnym oglądaniu |
| Oszczędna | 33 / 35 / 37 | Gdy liczy się miejsce |

**Format pliku:** domyślnie MP4. Gdy plik ma ścieżki, których MP4 nie pomieści (audio PCM, napisy-obrazki,
załączniki), zostanie zapisany jako MKV – powód widać w szczegółach zadania.

**Dopisek do nazwy:** w ustawieniach kolejki możesz dodać np. `_av1` – wynik nazywa się wtedy `klip.DVR_av1.mp4`,
więc w Everything łatwo go odróżnić od oryginału.

**Weryfikacja:** pełna dekoduje cały plik (zalecana), szybka – trzy 10-sekundowe fragmenty.
W obu przypadkach sprawdzana jest też długość i komplet ścieżek audio/napisów.

Enkodery AMD (AMF) i Intel (QSV) kodują w trybie docelowego bitrate (wyliczonego z tej samej tabeli
co szacunki), bo ich skale jakości różnią się między sterownikami.

## Długie kolejki (v0.5)

- **Równoległe kodowania** – w ustawieniach kolejki. Na karcie NVIDIA RTX 40 „Automatycznie” koduje 2 pliki naraz
  (karta ma dwa enkodery). Przy kodowaniu procesorem (SVT-AV1) zostaw 1 – i tak używa wszystkich rdzeni.
- **Po zakończeniu kolejki** – uśpij, hibernuj albo wyłącz komputer. Jednorazowo, z 60 s na anulowanie.
- **Kalibracja szacunków** – po 5 zakodowanych plikach w danej rozdzielczości szacunki i rekomendacje
  liczą się z Twoich realnych wyników (informacja pod tabelą Nagrań i w ustawieniach kolejki).

## Kompletne archiwum (v0.4)

Zakładka **Archiwum docelowe** pokazuje, ile nagrań jest już w folderze docelowym i czego jeszcze brakuje.
Przycisk **Dokończ archiwum** dodaje do kolejki:

- kopie bez zmian plików, których nie warto kompresować (i nieczytelnych) – żeby archiwum było kompletne,
- przeniesienie wyników z `_gyvt_staging` (zakodowanych w v0.2),
- weryfikację wyników, które jej jeszcze nie przeszły.

Gdy wszystko jest gotowe, pojawia się „Archiwum kompletne”. Raport „oryginał → plik w archiwum” można pobrać
albo zapisać w folderze docelowym. **Oryginały usuwasz sam** – aplikacja nigdy tego nie robi.

## Co robi v0.1

- **Skan folderu** (także dysku sieciowego / NAS): znajduje nagrania (`.mkv`, `.mp4`, `.mov`, `.avi`, …),
  czyta je przez `ffprobe` równolegle. Ponowny skan czyta tylko nowe i zmienione pliki.
- **Raport z rekomendacją** dla każdego pliku: *Kompresuj / Do rozważenia / Nie warto / Błąd*, z szacowanym
  rozmiarem po kompresji do AV1, flagami HDR/VFR i listą ścieżek audio. Filtry, sortowanie, eksport CSV.
- **Zaznaczanie plików** – zaznaczone trafią do kolejki kodowania w następnej wersji.
- **Diagnostyka** – wykrywa CPU/GPU, wersję ffmpeg i próbnie koduje każdym enkoderem
  (NVENC, AMF, Quick Sync, SVT-AV1, x265), żeby pokazać, co faktycznie działa na tym komputerze.

### Jak liczona jest rekomendacja

Miarą jest **bpp** (bity na piksel na klatkę) = bitrate wideo / (szerokość × wysokość × fps).
Nagrania z OBS-a w wysokiej jakości mają zwykle 0,15–0,5 bpp, a AV1 w jakości archiwalnej
wystarcza ok. 0,04–0,07 bpp (mniej dla wyższych rozdzielczości). Progi są w `config.toml` → `[analysis]`.
To szacunek – dokładne liczby da próbne kodowanie fragmentu (planowane).

## Plan

- ~~**v0.2** – kolejka i kodowanie, próbki~~ ✔
- ~~**v0.3** – weryfikacja, folder docelowy, MP4~~ ✔
- ~~**v0.4** – kompletne archiwum, drzewo folderów, skąd → dokąd~~ ✔
- ~~**v0.5** – równoległe kodowania, akcja po kolejce, kalibracja szacunków~~ ✔
- Później: harmonogram (np. tylko w nocy), VMAF, EXE z ikoną w zasobniku.

## Dla dewelopera

```
gyvt/
  __main__.py     start serwera, otwarcie przeglądarki
  app.py          API (FastAPI) + serwowanie panelu
  scanner.py      skan folderu w tle
  analyzer.py     heurystyka rekomendacji
  diagnostics.py  testy enkoderów
  encoding.py     komenda ffmpeg (ścieżki, jakość, enkodery, kolor), MP4/MKV, folder docelowy
  encode_queue.py kolejka: kodowanie → weryfikacja → nazwa, próbki (worker w tle)
  verify.py       sprawdzanie wyniku (długość, ścieżki, dekodowanie)
  archive.py      stan każdego nagrania względem folderu docelowego, raport
  calibration.py  szacunki z mediany Twoich zakodowanych plików
  backup.py       kopie zapasowe bazy (backups/), przywracanie przy starcie
  filetimes.py    daty z oryginału na wynik
  ffmpeg.py       uruchamianie ffmpeg/ffprobe, parsowanie wyników
  db.py           SQLite + migracje schematu
  static/         panel: index.html, app.js, style.css, Alpine.js (bez budowania)
```

Ręczne uruchomienie: `uv run python -m gyvt`.
