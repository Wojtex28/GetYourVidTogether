# GetYourVidTogether

Lokalna aplikacja do porządkowania archiwum nagrań z gier. Skanuje folder, ocenia każde nagranie
i (w kolejnych wersjach) kompresuje do AV1, weryfikuje wynik i składa gotowe archiwum obok oryginału.

Działa w całości na Twoim komputerze: mały serwer w Pythonie + panel w przeglądarce
(`http://127.0.0.1:8765`). Nic nie jest wysyłane do internetu.

> **Oryginały nigdy nie są modyfikowane ani usuwane.** Skan i diagnostyka tylko czytają pliki,
> a kodowanie zapisuje wyniki do osobnego folderu `_gyvt_staging` wewnątrz skanowanego folderu.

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

## Kodowanie (v0.2)

1. W **Archiwum** zaznacz pliki i kliknij **Do kolejki** (albo otwórz plik i kliknij **Dodaj do kolejki**).
2. Nie jesteś pewien jakości? W szczegółach pliku kliknij **Zrób próbkę** – zakoduje 20 s ze środka
   nagrania i pozwoli odtworzyć ten sam fragment oryginału i po kompresji.
3. W zakładce **Kolejka** wybierz enkoder i jakość, potem **Start**.

Wyniki: `<skanowany folder>\_gyvt_staging\…` z tą samą strukturą podfolderów, zawsze jako `.mkv`.
Plik w trakcie kodowania ma końcówkę `.gyvt-part.mkv` – jeśli widzisz taki plik, nie jest skończony.
Zamknięcie aplikacji w trakcie kodowania jest bezpieczne: niedokończony plik zostanie usunięty,
a po ponownym uruchomieniu wróci do kolejki (kliknij Start).

| Jakość | AV1 CRF/CQ (1080p / 1440p / 4K) | Do czego |
|---|---|---|
| Archiwalna | 26 / 28 / 30 | Gdy liczy się każdy detal |
| Zbalansowana | 29 / 31 / 33 | Domyślna – bez widocznych różnic przy normalnym oglądaniu |
| Oszczędna | 33 / 35 / 37 | Gdy liczy się miejsce |

Enkodery AMD (AMF) i Intel (QSV) kodują w trybie docelowego bitrate (wyliczonego z tej samej tabeli
co szacunki), bo ich skale jakości różnią się między sterownikami.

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

- ~~**v0.2** – kolejka i kodowanie do `_gyvt_staging`, próbki~~ ✔
- **v0.3** – weryfikacja: czas trwania, liczba ścieżek, pełne zdekodowanie bez błędów, opcjonalnie VMAF.
- **v0.4** – „Ready to go”: złożenie kompletnego archiwum w katalogu obok (skompresowane + oryginały plików,
  których nie warto ruszać), z zachowaniem struktury folderów i dat. Oryginały zostają nietknięte.

## Dla dewelopera

```
gyvt/
  __main__.py     start serwera, otwarcie przeglądarki
  app.py          API (FastAPI) + serwowanie panelu
  scanner.py      skan folderu w tle
  analyzer.py     heurystyka rekomendacji
  diagnostics.py  testy enkoderów
  encoding.py     budowanie komendy ffmpeg (ścieżki, jakość, enkodery, kolor)
  encode_queue.py kolejka kodowania i próbki (worker w tle)
  ffmpeg.py       uruchamianie ffmpeg/ffprobe, parsowanie wyników
  db.py           SQLite + migracje schematu
  static/         panel: index.html, app.js, style.css, Alpine.js (bez budowania)
```

Ręczne uruchomienie: `uv run python -m gyvt`.
