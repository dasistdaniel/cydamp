@echo off
rem CYDamp: Windows-Teile testen. Doppelklick genuegt; Ergebnis steht in ergebnis.txt.
setlocal
where uv >nul 2>nul
if errorlevel 1 (
  echo uv ist nicht installiert. Installieren mit:
  echo   winget install --id=astral-sh.uv -e
  echo Danach dieses Fenster schliessen und neu starten.
  pause
  exit /b 1
)
uv run --script "%~dp0windows_test.py"
pause
