@echo off
chcp 65001 >nul
cd /d "%~dp0"
title GetYourVidTogether

where uv >nul 2>nul
if errorlevel 1 (
  echo [!] Nie znaleziono "uv". Zainstaluj go poleceniem:
  echo     winget install astral-sh.uv
  echo     a potem zamknij i otworz ponownie to okno.
  pause
  exit /b 1
)

echo Uruchamiam GetYourVidTogether... (zamknij to okno, aby wylaczyc aplikacje)
uv run python -m gyvt
if errorlevel 1 pause
