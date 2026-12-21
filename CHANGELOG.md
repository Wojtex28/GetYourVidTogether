# Zmiany

## v0.11.3 – 2026-12-22
### Naprawione
- Trudne nagrania kodowane na procesorze kończyły jako „Bez zysku”: SVT-AV1 przekracza zadany limit bitrate'u
  (limit 80% → wynik ok. 95% oryginału). Limit dla SVT-AV1 to teraz 65% (w teście wynik 79%). NVENC bez zmian.
### Dodane
- Kolejka: „Ponów „Bez zysku” z procesora” – ponawia pliki odrzucone przed tą wersją.

## v0.11.2 – 2026-12-16
### Naprawione
- Ponowne kodowanie pliku, który miał już wynik w archiwum: gdy nowe kodowanie się nie udało (obraz niezgodny / bez
  zysku) i do archiwum trafiła kopia oryginału, **stary wynik `…_av1.mp4` zostawał obok kopii**. Kopia oryginału
  zastępuje teraz ostatni *gotowy* wynik (`latest_job(..., status="done")`), a nie ostatnie zadanie kodowania.

## v0.11.1 – 2026-12-15
### Naprawione
- Poprawianie **zakończonego** udziału, którego oryginały są już usunięte („Otwórz ponownie”):
  - lista pozostałych plików z chwili zakończenia nie jest już kasowana przy ponownym otwarciu – sprawdzenie
    i ponowne zakończenie z niej korzystają (wcześniej po usunięciu oryginałów przepadała);
  - ponowny skan takiego udziału nie usuwa z pamięci nagrań, których oryginałów nie ma (są w archiwum);
  - „Usuń z listy (brak oryginału)” usuwa tylko nagrania, których jeszcze nie ma w archiwum.
  Test: zakończenie → usunięcie oryginałów → ponowne otwarcie → skan (3/3 zostają) → przywrócenie jednego oryginału
  i ponowne kodowanie → sprawdzenie OK → ponowne zakończenie z zachowaną listą pozostałych plików.

## v0.11.0 – 2026-12-15
### Naprawione
- **Wyniki ze „śmieciami” zamiast obrazu.** Uszkodzone klipy ShadowPlay (u Wojciecha: CS2, pierwsze ~40 s to losowe
  bajty) zawierają fałszywe „nagłówki strumienia” (SPS/PPS), które nadpisywały prawdziwe – cała dalsza, w oryginale
  czysta, część dekodowała się jako śmieci i tak była kodowana. Weryfikacja techniczna tego nie wykrywała.
  - Wykrywanie podczas kodowania (`sps_id … out of range`, `non-existing PPS`, `crop values invalid`) i druga próba
    z pominięciem nagłówków wewnątrz strumienia (`-bsf:v filter_units=remove_types=7|8`, HEVC: 32|33|34; tylko MP4/MOV,
    gdzie prawdziwe nagłówki są w opisie ścieżki).
### Dodane
- **Porównanie obrazu po każdym kodowaniu** (`visual.py`): 5 punktów nagrania, klatka wyniku vs najlepiej pasująca
  klatka oryginału z okna ±1 s (64×36, skala szarości, korelacja). Dobry wynik ~0,95–1,0, śmieci ~0,0–0,3.
  Obraz niezgodny → druga próba bez nagłówków; nadal niezgodny → wynik odrzucony, **do archiwum trafia oryginał bez
  zmian** (zadanie „Obraz niezgodny → kopia”).
- „Sprawdź archiwum” – tryb **Obraz**: porównanie obrazu każdego skompresowanego nagrania z oryginałem, przycisk
  **„Zastąp oryginałami”** (kopia oryginału, wynik usuwany po udanej kopii) obok „Koduj ponownie”. W udziałach bez
  oryginałów: lista „Do obejrzenia” – nagrania, których oryginał miał uszkodzone klatki.

## v0.10.10 – 2026-12-15
Przegląd całej aplikacji pod kątem błędów typu „niewidoczny przycisk / ślepa uliczka”.
### Naprawione
- Przycisk „Usuń z listy (brak oryginału)” z v0.10.9 się nie pokazywał: w `<template x-if>` Alpine renderuje tylko
  pierwszy element. Teraz oba przyciski są w jednym `<span class="btn-row">`.
- Karta udziału i Archiwum docelowe liczyły pliki inaczej: nieudana kopia była na karcie „do skopiowania” (a okno
  „Dokończ archiwum” nic z nią nie robiło), plik bez kodowania z nieudaną kopią nie był liczony jako błąd (NULL w SQL),
  pliki czekające na weryfikację nie były liczone wcale. Teraz kategorie na karcie = stany w Archiwum
  (+ „N do weryfikacji” na karcie).
- „Sprawdź archiwum”: uszkodzona/brakująca **kopia** nie miała żadnego przycisku naprawy – jest „Skopiuj ponownie”;
  kopia może zastąpić własną wcześniejszą, uszkodzoną kopię (`db.wrote_path`), ale nigdy obcego pliku.
- Okno „Dokończ archiwum”: „czekają na weryfikację” nie trafia już do „tego okno nie ruszy” (okno je weryfikuje).
- Archiwum docelowe: tekst pod „Dokończ archiwum” mówi o pozycjach wymagających decyzji; rozmiar przy
  „Kopiowanie nieudane” = rozmiar oryginału. Kolejka: „Pokaż” także przy gotowych kopiach.
- Ikona karty przeglądarki (wcześniej 404 na favicon), nieużywane importy.
### Dodane
- `tools/check_ui.py` – statyczne sprawdzenie panelu (nieznane nazwy w wyrażeniach Alpine, `x-if` z kilkoma
  elementami, metody bez `this.`); `tools/ui_smoke.py` – przejście po zakładkach w prawdziwej przeglądarce
  (błędy JS i HTTP).

## v0.10.9 – 2026-12-15
### Dodane
- Archiwum docelowe: przy „Kopiowanie nieudane – Plik źródłowy nie istnieje” przycisk **„Usuń z listy (brak oryginału)”**
  (`/api/shares/{id}/forget-missing`) – nagrania, których oryginał usunięto z dysku, znikają z listy udziału bez
  ponownego skanu. Zmienia tylko bazę aplikacji, żaden plik na dysku nie jest ruszany.

## v0.10.8 – 2026-12-15
### Naprawione
- Okno „Dokończ archiwum…” nie pokazywało plików z nieudanym kopiowaniem (i czekających na weryfikację) – wyglądało,
  jakby nie było nic do zrobienia, choć jedno nagranie brakowało. Teraz są w „wymaga uwagi” z odnośnikiem do Archiwum.

## v0.10.7 – 2026-12-15
### Naprawione
- **Pętla „Skopiuj bez zmian” → sprawdzenie → dalej „Kodowanie nieudane”.** Gdy kopia oryginału się nie udała
  (np. w archiwum leży już inny plik o tej nazwie), plik dalej figurował jako „Kodowanie nieudane”, a powód błędu
  kopii był widoczny tylko w Kolejce. Teraz w Archiwum docelowym jest osobna pozycja „Kopiowanie nieudane” z powodem
  przy nazwie pliku i przyciskiem „Skopiuj ponownie”; przy nieudanych kodowaniach też widać powód.
- „Skopiuj bez zmian” działa także dla plików, których ffprobe nie odczytał (wcześniej przycisk nic nie robił,
  bez komunikatu) i gdy lista nagrań nie była wczytana. Gdy nic nie da się dodać – jest komunikat.
- Kopię oryginału można dodać ponownie, gdy poprzednia była „gotowa”, ale pliku w archiwum już nie ma.

## v0.10.6 – 2026-12-15
### Naprawione
- **Jeden uszkodzony plik zatrzymywał całą kolejkę** („Enkoder av1_nvenc nie uruchomił się – kolejka wstrzymana”).
  U Wojciecha: klip CS2, z którego dekoder zwraca klatki o zbyt małym rozmiarze → NVENC „Frame dimensions are less
  than the minimum supported value”. Teraz po „Error while opening encoder” aplikacja robi szybki test enkodera
  na obrazie testowym (`diagnostics.encoder_works`): działa → błąd dotyczy tylko tego pliku, kolejka idzie dalej;
  nie działa → kolejka wstrzymana jak dotąd.
- Klatki o zbyt małym rozmiarze: druga próba w stałym rozmiarze z nagłówka oryginału (jak przy zmianie
  rozdzielczości), a gdy to nie pomoże – czytelny komunikat z podpowiedzią „Kopiuj bez zmian”.
- „Do kolejki kompresji” pomija pliki „Bez zysku”, które mają już w archiwum kopię oryginału (ponownie: „Koduj ponownie”).
- Napis „Kolejka/udział zakończony” znika po dodaniu nowych zadań.
- Gdy w kolejce czekały same kopie (np. po „Dokończ archiwum…”), Kolejka pokazywała „Kolejka pusta” i wyszarzony
  Start – nie dało się ich uruchomić. Teraz kopie/przeniesienia/weryfikacje są liczone (`queue_stats.queued_other`).

## v0.10.5 – 2026-12-14
### Naprawione
- **Pliki po kompresji potrafiły być większe od oryginału** (u Wojciecha klipy Battlefield 6: udział urósł o 2,4 GB).
  Przy stałej jakości (CQ/CRF) enkoder dokłada bity w trudnych scenach (dym, cząsteczki, szum, artefakty H.264).
  - Limit bitrate'u: wynik ma co najwyżej 80% bitrate'u wideo oryginału (`-maxrate`/`-bufsize`, w SVT-AV1 tryb
    „capped CRF”). Pomijany powyżej 100 Mb/s (granica SVT-AV1; takie nagrania i tak nie rosną).
    Test: zaszumiony klip H.264 2,5 MB → 9 MB bez limitu, 1,4 MB z limitem.
  - Bezpiecznik: wynik ≥ 90% oryginału jest odrzucany, a do archiwum trafia kopia oryginału bez zmian
    (zadanie „Bez zysku” z wyjaśnieniem w Kolejce).
  - Naprawa gotowych: na karcie udziału „N po kompresji większych lub prawie takich jak oryginał” i przycisk
    „Zamień na oryginały…” (`/api/shares/{id}/no-gain`). Wynik kompresji jest usuwany z folderu docelowego dopiero
    po udanej kopii oryginału.
- „Odzyskane miejsce” na czerwono i jako „urosło o…”, gdy pliki urosły; liczone tylko z ostatniego kodowania pliku.
- Nagrania: pliki skopiowane bez zmian mają status „Skopiowany ✓” (wcześniej np. „Błąd”/„Przerwany”).

## v0.10.4 – 2026-12-14
### Naprawione
- Okno „Sprawdź archiwum” / „Zakończ udział” pokazywało stary wynik po „Koduj ponownie” bez żadnej informacji. Teraz widać pasek
  „Od tego sprawdzenia zmieniło się N nagrań” i znaczek „zmienione po sprawdzeniu” przy pozycjach (`changed_file_ids`
  w `/api/shares/{id}/validation`, `db.changed_since`).
- Kolejka nie uruchomi dwóch kodowań tego samego pliku naraz (np. GPU + procesor) – `claim_next_job` pomija plik, który już
  się koduje. Dwa równoległe kodowania pisały do tego samego wyniku i zapisany rozmiar mógł nie zgadzać się z plikiem
  („Inny rozmiar niż zapisany”).

## v0.10.3 – 2026-12-14

- **Fałszywa informacja o obrocie obrazu w uszkodzonych klatkach.** H.264 może nieść instrukcję „obróć obraz o X°”;
  uszkodzona klatka potrafi ją podać w połowie nagrania. ffmpeg wstawiał wtedy filtr obrotu, który się wysypywał
  („Failed to configure output pad on rotate”, u Wojciecha klip CS2) albo zmieniał wymiary obrazu (NVENC tego nie
  obsługuje). Kodowanie działa teraz bez automatycznego obracania (`-noautorotate`) – nagrania z gier go nie
  potrzebują.
- Poprawka v0.10.2: druga próba w stałym rozmiarze nigdy się nie uruchamiała – ffmpeg pisze o zmianie parametrów
  obrazu tylko na szczegółowym poziomie logu, a aplikacja zbiera same błędy. Teraz reaguje też na
  „Error reinitializing filters”.
- Czytelne komunikaty dla obu przypadków.

## v0.10.2 – 2026-12-13

- **Uszkodzone informacje o kolorach w oryginale.** Uszkodzona klatka potrafi „zmienić” w trakcie nagrania opis
  kolorów na śmieciowe wartości (u Wojciecha: krzywa przejścia `log316` w klipie Minecraft) – nowy ffmpeg odmawiał
  wtedy konwersji obrazu („swscaler: Unsupported input”, kod -129/-95) i kodowanie padało. Teraz każda klatka
  dostaje opis kolorów z nagłówka oryginału (filtr `setparams`; zmienia tylko opis, nie piksele), a nietypowe
  wartości są traktowane jak „nieznane”. Dla zwykłych plików wynik jest taki sam jak wcześniej.
- **Nagrania ze zmienną rozdzielczością** (np. gra w oknie): gdy kodowanie padnie, a w logu jest zmiana parametrów
  obrazu, automatyczna druga próba w stałym rozmiarze – największym z nagrania; mniejsze fragmenty skalowane
  z zachowaniem proporcji (ew. czarne pasy). Uwaga w Kolejce wymienia rozmiary.
- Czytelne komunikaty dla obu przypadków zamiast mylącego „Brak obsługi 10-bit” (ta podpowiedź reaguje już tylko
  na konkretne komunikaty enkodera).

## v0.10.1 – 2026-12-13

- **Nowa opcja „Wszystkie rdzenie”** (Windows, domyślnie włączona). Windows 11 traktuje ffmpeg (proces bez okna)
  jak zadanie w tle i włącza mu oszczędzanie energii (EcoQoS) – na procesorach z rdzeniami P i E (np. i7-14700KF)
  kodowanie trafia wtedy tylko na rdzenie E, niezależnie od „Niskiego priorytetu”. Z tą opcją aplikacja prosi system
  o wyłączenie tego dławienia dla procesów ffmpeg (`SetProcessInformation` / ProcessPowerThrottling). Wyłączona =
  rdzenie P zostają wolne, kodowanie na procesorze wolniejsze.

## v0.10.0 – 2026-12-13

- **Dodatkowe kodowanie na procesorze.** Nowe ustawienie pod „Niski priorytet”: osobne stanowisko kolejki koduje
  jeszcze jeden plik naraz enkoderem SVT-AV1 na procesorze, równolegle z kodowaniami na karcie (NVENC). Bierze
  wyłącznie kodowania (próbki, kopie i weryfikacje zostają dla pozostałych), respektuje „tylko ten udział” i niski
  priorytet. Dostępne tylko, gdy główny enkoder to karta i SVT-AV1 działa (Diagnostyka).
- **Znaczek CPU** przy nagraniach zakodowanych na procesorze – w Nagraniach (pod statusem), w liście zadań
  i na karcie bieżącego kodowania („PROCESOR”); w podsumowaniu Udziałów „w tym N na procesorze”.

## v0.9.5 – 2026-12-11

- Poprawka weryfikacji: linia ffmpeg „Last message repeated N times” (bez znacznika strumienia) była liczona jako
  błąd obrazu i odrzucała plik („Weryfikacja nieudana: Błędy dekodowania: Last message repeated 1 times”).
  Teraz należy do poprzedniego komunikatu – przy uszkodzonym dźwięku oryginału plik przechodzi naprawę dźwięku
  jak pozostałe.

## v0.9.4 – 2026-12-10

- **Kolejka dla jednego udziału.** W widoku „Bieżący udział” przycisk **Start – ten udział** koduje wyłącznie ten
  udział; zadania innych udziałów czekają w kolejce. Po jego zakończeniu kolejka staje („Udział … zakończony”),
  a „Po zakończeniu kolejki” (uśpij/wyłącz) zadziała właśnie wtedy. W widoku „Wszystkie udziały” **Start – wszystkie**
  działa jak dotąd.
- Pod stanem kolejki widać, co jest kodowane („Koduje: tylko …” / „wszystkie udziały po kolei”). Gdy kolejka koduje
  inny udział, w widoku bieżącego jest przycisk **Koduj tylko ten udział** (pliki w trakcie zostaną dokończone).
- „Dokończ archiwum…” z „uruchom kolejkę od razu” startuje kolejkę tylko dla tego udziału.

## v0.9.3 – 2026-12-10

- **Uszkodzone oryginały są kodowane, a nie odrzucane.** ffmpeg dostaje `-max_error_rate 1.0` – uszkodzone klatki
  oryginału nie przerywają kodowania (wcześniej: kod 69 przy >2/3 nieczytelnych klatek). Kodowane jest to, co da się
  odczytać – tak jak pokazuje odtwarzacz – a wynik to **czysty plik bez błędów strumienia** (bezpieczny dla
  edytorów i programów graficznych). W Kolejce pojawia się uwaga „Oryginał ma uszkodzone klatki obrazu (N błędów
  odczytu)”.
- **Naprawa dźwięku**: gdy oryginał ma uszkodzone AAC, po kodowaniu krótki dodatkowy przebieg przekodowuje sam
  dźwięk do AAC (obraz bez zmian, nazwy ścieżek zachowane, bitrate nie niższy niż w oryginale, min. 128 kb/s)
  i ponownie weryfikuje – wynik dekoduje się bez żadnych błędów. Gdyby się nie udało, zostaje dźwięk skopiowany 1:1.
- **Prawdziwa przyczyna błędu**: opis bierze komunikat enkodera albo ostatni konkretny błąd, pomija szum dekodera
  oryginału i ogólniki („Conversion failed!”); podpowiedź „Brak obsługi 10-bit” już nie pojawia się przez przypadek.
- **Log ffmpeg** przy każdym nieudanym kodowaniu (przycisk „Log” w Kolejce, ostatnie 60 linii, kopiowanie do schowka).
- **Kopiuj bez zmian** jako alternatywa dla nieudanych kodowań – pojedynczo, zbiorczo („Skopiuj nieudane bez
  zmian”) i w Archiwum docelowym. „Ponów wszystkie nieudane” pomija pliki ze skopiowanym oryginałem.
- Baza: migracja v6 (`jobs.log_tail`).

## v0.9.2 – 2026-12-07

- **Udziały: podsumowanie wszystkich udziałów** nad kartami – odzyskane miejsce (przed → po, %), nagrania w archiwum
  (skompresowane / bez zmian), czas kodowania (realny – równoległe kodowania liczone raz – i łączna praca enkoderów),
  ile godzin nagrań przeszło przez enkoder, średnia szybkość i fps, od kiedy oraz ile udziałów (w tym zakończonych).
  Liczy się z historii zadań w bazie – także sprzed tej wersji.

## v0.9.1 – 2026-12-07

- **Kolejka: przełącznik „Wszystkie udziały / Bieżący udział”** (zapamiętywany). W widoku bieżącego udziału lista
  zadań, liczba w kolejce, czas pracy, „Gotowe”, „Przed → po”, „Odzyskane miejsce” i „Błędy” dotyczą tylko udziału
  wybranego na górnym pasku; obok widać, ile jest w całej kolejce. Start/wstrzymanie nadal działa na całą kolejkę.
- W widoku wszystkich udziałów każde zadanie i bieżące kodowanie ma znaczek z nazwą udziału; w widoku jednego udziału
  kodowanie z innego udziału jest przygaszone i oznaczone.

## v0.9.0 – 2026-12-07

- **Zakończ udział.** Gdy wszystkie nagrania są w archiwum, karta udziału pokazuje „Zakończ udział…”. Okno najpierw
  sprawdza archiwum (domyślnie dokładnie) – zakończyć można tylko po świeżym sprawdzeniu bez żadnych uwag
  (serwer pilnuje też, żeby po sprawdzeniu nic się nie zmieniło w kolejce ani w kopiowaniu pozostałych plików).
- Przy zakończeniu aplikacja zapamiętuje podsumowanie i listę pozostałych plików/folderów, zapisuje raport
  `_gyvt_raport.csv` w archiwum i przenosi udział do sekcji **Zakończone udziały** (kafelek z kreskowanym tłem,
  po usunięciu oryginałów szare „krateczki” i „Zakończony · oryginały usunięte”): liczby, oszczędność, folder
  archiwum, stan oryginałów („wciąż na dysku: N” albo „oryginałów nie ma już na dysku”).
- Zakończony udział można dalej **sprawdzać** (bez oryginałów – porównanie z tym, co zapamiętane), ale nie można go
  skanować, dodawać do kolejki ani „Dokończyć” – żeby usunięcie oryginałów niczego nie zepsuło. „Otwórz ponownie”
  cofa zakończenie.
- Aplikacja nadal **nie usuwa oryginałów** – robisz to sam.
- Baza: migracja v5 (`roots.closed_at`, `roots.closed_json`).

## v0.8.0 – 2026-12-07

- **Archiwum 1:1 z oryginałem.** „Dokończ archiwum…” kopiuje też **pozostałe pliki** (wszystko, co nie jest nagraniem,
  np. zrzuty ekranu ShadowPlay) i tworzy **brakujące foldery**, także puste. Domyślnie zaznaczone, z pełną listą
  w oknie potwierdzenia. Kopiują się od razu w tle (postęp na karcie udziału, można przerwać), bez nadpisywania,
  przez `*.gyvt-part`, z datami jak w oryginale. Pomijane: `Thumbs.db`, `.DS_Store`.
- **Sprawdź archiwum** obejmuje pozostałe pliki i foldery („Pozostałe pliki: X z Y · foldery: X z Y”).
- Ostrzeżenie o nowych nagraniach, które pojawiły się w udziale od ostatniego skanu.
- „Dokończ archiwum…” jest dostępne także wtedy, gdy wszystkie nagrania są już w archiwum.

## v0.7.0 – 2026-12-07

- **Sprawdź archiwum** – nowy przycisk na karcie każdego udziału. Dla każdego nagrania sprawdza, czy jest w folderze
  docelowym, czy rozmiar zgadza się co do bajta (z zapisanym po kodowaniu / z oryginałem przy kopii) i czy data jest
  jak w oryginale. Tryb **dokładny** dodatkowo czyta każdy plik przez ffprobe (długość, ścieżki audio, napisy).
  Przegląda też folder docelowy: pliki, których aplikacja nie zna, i pozostałości `.gyvt-part`.
- **Znalezione pod inną nazwą**: brakujący wynik + nieznany plik o identycznym rozmiarze → „Przyjmij nowe nazwy”
  (zmienia tylko zapis w aplikacji, bez ponownego kodowania).
- **Popraw daty** dla plików w archiwum z inną datą niż oryginał; **Koduj ponownie** dla uszkodzonych wyników;
  przejście do „Dokończ archiwum…” dla nagrań, których jeszcze nie ma w archiwum.
- Karta udziału pokazuje wynik ostatniego sprawdzenia („✓ Sprawdzone – wszystko na miejscu” albo liczbę spraw
  do wyjaśnienia).

## v0.6.2 – 2026-12-07

- **„Dokończ archiwum” na karcie udziału.** Każda karta w zakładce Udziały pokazuje, ile nagrań czeka na skopiowanie
  bez zmian (i ile jeszcze na kompresję), i ma własny przycisk „Dokończ archiwum…”. Działa zawsze na cały ten udział.
- **Okno potwierdzenia** przed dodaniem do kolejki: skąd → dokąd, pełna lista plików do skopiowania (i przeniesienia
  z `_gyvt_staging`) z rozmiarami, opcja „skopiuj też czekające na kompresję” (domyślnie wyłączona), ostrzeżenie
  o nagraniach wymagających uwagi, „uruchom kolejkę od razu”. Serwer odrzuca operację, jeśli udział w oknie
  nie zgadza się z tym, którego dotyczy żądanie.
- Archiwum docelowe: bez dzielenia na podfoldery – plan, raport i „Dokończ archiwum…” zawsze dla całego udziału.

## v0.6.1 – 2026-12-07

- Drzewo folderów: szersze domyślnie (330 px), większe nazwy i grubsze paski, nazwa folderu w pierwszej linii
  na całą szerokość, a pod nią pasek z liczbami „gotowe/wszystkie · rozmiar” – nic nie wystaje poza ramkę.
  W nagłówku łączny postęp udziału („92% gotowe”).

## v0.6.0 – 2026-12-07

- **Udziały**: nowa pierwsza zakładka. Każdy dodany folder z nagraniami to osobny udział z własną kartą –
  liczba nagrań, postęp (gotowe / w kolejce / z błędem), odzyskane miejsce, folder docelowy, „Archiwum kompletne ✓”,
  akcje: Nagrania, Archiwum docelowe, Skanuj ponownie, Usuń z listy. Dodawanie nowych udziałów jest tutaj.
- **Przełącznik udziału** na górnym pasku (zapamiętywany) – Nagrania i Archiwum docelowe zawsze pokazują
  aktywny udział. Nagrania mają nagłówek udziału z „Skanuj ponownie”.
- **Dokończ archiwum dla podfolderu**: w Archiwum docelowym wybór zakresu (cały udział albo dowolny podfolder);
  w Nagraniach przy wybranym folderze przycisk „Archiwum tego folderu →”. Plan, Dokończ i raport CSV dotyczą
  tylko wybranego zakresu.
- **Kopie zapasowe** stanu aplikacji w folderze `backups\` obok programu: przy starcie, co 6 godzin i na żądanie
  (Diagnostyka → Kopie zapasowe); przywracanie z listy przy następnym uruchomieniu (obecny stan zapisuje się wtedy
  jako osobna kopia).

## v0.5.5 – 2026-12-07

- Poprawka: część klipów ShadowPlay ma **uszkodzone fragmenty dźwięku już w oryginale** (błędy AAC typu
  „Input buffer exhausted before END element”, „Number of bands exceeds limit”). Audio jest kopiowane 1:1,
  więc wynik miał te same błędy i weryfikacja go odrzucała. Teraz weryfikacja rozdziela błędy obrazu i dźwięku:
  - błąd obrazu → odrzucenie (jak dotąd),
  - błąd dźwięku → sprawdzenie audio oryginału; jeśli oryginał ma te same uszkodzenia, plik przechodzi
    z uwagą „Oryginał ma uszkodzone fragmenty dźwięku … skopiowane bez zmian”; jeśli oryginał jest czysty
    (czyli uszkodzenie powstało u nas) – odrzucenie.
- Przycisk **Ponów wszystkie nieudane** w Kolejce.

## v0.5.4 – 2026-12-06

Dokładniejsze drzewo folderów w Nagraniach:
- na górze **zeskanowany folder** (np. `E:\Nagrania`) z postępem całości, poniżej pełna hierarchia z liniami zagłębienia,
- **pełne nazwy** folderów (zawijają się zamiast ucinać), przyciski **rozwiń / zwiń** wszystkie,
- przy każdym folderze **gotowe/wszystkie** (np. `32/177`) i pasek: zielony = gotowe w archiwum, niebieski = w kolejce/w trakcie;
  postęp folderów nadrzędnych sumuje podfoldery,
- foldery nadrzędne wybranego folderu są podświetlone i zawsze rozwinięte, nad tabelą klikalna ścieżka
  (`E:\Nagrania › … › Sezon 2`) z postępem wybranego folderu,
- szerokość panelu można zmienić, ciągnąc za jego prawy dolny róg (zapamiętywana).

## v0.5.3 – 2026-12-06

- Poprawka: klipy ShadowPlay z „czkawką” (dwie klatki z tym samym znacznikiem czasu) nie przechodziły weryfikacji
  („non monotonically increasing dts”). Kodowanie pomija teraz zdublowaną klatkę (`-fps_mode vfr`, nadal bez
  wymuszania stałego fps), a weryfikacja nie traktuje komunikatów o znacznikach czasu jako błędu dekodowania.
  Pliki z tym błędem wystarczy kliknąć **Ponów**.
- Daty: wynik dostaje teraz także **datę utworzenia** oryginału (Windows), a nie tylko datę modyfikacji, oraz
  znacznik „Data nośnika” (creation_time), jeśli oryginał go nie miał. Pliki zakodowane i skopiowane wcześniej
  są poprawiane automatycznie przy pierwszym uruchomieniu tej wersji.

## v0.5.2 – 2026-12-06

- **Dopisek do nazwy pliku po kompresji** (Kolejka → Ustawienia): np. `_av1` → `klip.DVR_av1.mp4`, gotowe propozycje
  `_av1`, `-c`, `-k` albo własny (do 20 znaków). Ułatwia odróżnienie wyników od oryginałów w Everything i Eksploratorze.
  Kopie bez zmian („Nie warto”) zachowują oryginalną nazwę.
- Poprawka układu Kolejki: długie nazwy folderów nie rozpychają już ekranu; bieżące zadania są w lewej kolumnie
  pod stanem kolejki, obok ustawień.

## v0.5.1 – 2026-12-06

- Poprawka: po aktualizacji przeglądarka mogła pokazać nową stronę ze starymi stylami i skryptem
  (puste kafelki, nieostylowane drzewo folderów). Pliki panelu mają teraz wersję w adresie i są zawsze
  sprawdzane z serwerem.

## v0.5.0 – 2026-12-06

Szybciej i wygodniej przy długich kolejkach.

- **Równoległe kodowania**: 1–3 pliki naraz, domyślnie „Automatycznie” = 2 dla kart NVIDIA (RTX 40 ma dwa
  enkodery NVENC), 1 dla procesora. Każde bieżące zadanie ma własną kartę z postępem; „Przerwij bieżący”
  zatrzymuje wszystkie i odkłada je z powrotem do kolejki. Czas do końca kolejki uwzględnia równoległość.
- **Po zakończeniu kolejki**: nic / uśpij / hibernuj / wyłącz komputer. Działa jednorazowo – po wykonaniu
  wraca do „Nic nie rób” – i daje 60 s na anulowanie (baner z przyciskiem **Anuluj**).
- **Kalibracja szacunków**: gdy w danej rozdzielczości będzie co najmniej 5 zakodowanych plików (albo próbek),
  szacunki „Po kompr.” i rekomendacje liczą się z mediany Twoich prawdziwych wyników zamiast z tabeli.
  Przeliczają się same po kolejnych plikach i po zmianie enkodera/jakości.

## v0.4.0 – 2026-12-06

„Ready to go” – kompletne archiwum – i nowy układ interfejsu.

- Nowa zakładka **Archiwum docelowe**: „oryginały → kompletne archiwum”, pasek postępu (ile nagrań już jest
  w folderze docelowym), stan każdej grupy nagrań z przykładami i akcjami, szacowany rozmiar archiwum.
- Przycisk **Dokończ archiwum** dodaje do kolejki wszystko, czego brakuje:
  - **kopie bez zmian** plików, których nie warto kompresować, i plików nieczytelnych (z datą jak w oryginale),
  - **przeniesienie** zweryfikowanych wyników z `_gyvt_staging` (v0.2) do folderu docelowego (pusty `_gyvt_staging` znika),
  - **weryfikację** wyników, które jej jeszcze nie przeszły.
  Opcjonalnie od razu kopiuje też nagrania czekające na kompresję – po skompresowaniu kopia zostaje zastąpiona.
- **Raport CSV** „oryginał → plik w archiwum” (do pobrania albo zapisany jako `_gyvt_raport.csv` w folderze docelowym).
- Zakładka **Nagrania** (dawniej Archiwum): **drzewo folderów** z liczbą plików, rozmiarem i paskiem „gotowe w archiwum”,
  statystyki dla wybranego folderu, **pasek zaznaczenia** na dole (ile, ile GB → ile po kompresji, ile już gotowych,
  Do kolejki kompresji / Próbki / Odznacz).
- Szczegóły pliku pokazują **Skąd → Dokąd**: dokładna ścieżka oryginału i pliku w archiwum oraz stan.
- Kolejka obsługuje nowe zadania: Kopia bez zmian i Przeniesienie (z postępem w MB/s).
- Bezpieczeństwo: kopia nigdy nie nadpisuje innego pliku w archiwum; przenosić można wyłącznie wyniki z `_gyvt_staging`;
  oryginały nadal nie są ruszane.

## v0.3.0 – 2026-12-06

Weryfikacja, folder docelowy i MP4.

- **Folder docelowy** dla każdego zeskanowanego folderu – domyślnie obok, np. `F:\Plays2023 (skompresowane)`,
  można zmienić przyciskiem **Zmień…** pod listą folderów. Struktura podfolderów i daty plików zachowane.
  Folder docelowy nie może być folderem z oryginałami; skaner go pomija.
- **Format pliku**: domyślnie **MP4** (miniatury w Eksploratorze, działa wszędzie), do wyboru MKV albo „Jak oryginał”.
  Gdy plik ma ścieżki, których MP4 nie pomieści (np. audio PCM, napisy-obrazki), zapisuje się jako MKV z wyjaśnieniem.
  Nazwy ścieżek audio (np. „Gra”, „Mikrofon”) zachowane także w MP4.
- **Weryfikacja** każdego zakodowanego pliku: długość zgodna z oryginałem, te same ścieżki audio i napisy,
  dekodowanie bez błędów (pełne albo szybkie – 3 fragmenty). Plik dostaje właściwą nazwę **dopiero po udanej
  weryfikacji** – w folderze docelowym plik pod normalną nazwą = plik sprawdzony.
- Weryfikacja wyników z v0.2 (z `_gyvt_staging`) przyciskiem w zakładce Kolejka.
- Statusy: Gotowy ✓ / Do weryfikacji / Weryfikacja ✗, z powodem w szczegółach pliku.
- **Filtr po folderze** w Archiwum (u Ciebie: po grze) z liczbą plików i rozmiarem.
- Wydajność przy tysiącach plików: lista zadań pokazuje bieżące + pierwsze 100 oczekujących,
  Archiwum odświeża tylko pliki, które się zmieniły.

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
