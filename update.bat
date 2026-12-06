@echo off
chcp 65001 >nul
cd /d "%~dp0"
title GetYourVidTogether - aktualizacja

echo Pobieram najnowsza wersje z GitHuba...
git pull --ff-only
if errorlevel 1 (
  echo.
  echo [!] Aktualizacja nie powiodla sie.
  echo     Najczesciej oznacza to, ze zmieniles recznie jakis plik z repo.
  echo     Swoje ustawienia trzymaj w config.local.toml - tego pliku git nie rusza.
  echo     Zeby zobaczyc zmienione pliki:  git status
  pause
  exit /b 1
)

echo.
echo Synchronizuje zaleznosci...
uv sync
if errorlevel 1 (
  echo [!] uv sync nie powiodl sie.
  pause
  exit /b 1
)

echo.
for /f "delims=" %%v in ('git describe --tags --always') do echo Gotowe. Aktualna wersja: %%v
echo Uruchom start.bat
pause
