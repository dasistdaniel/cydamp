@echo off
rem CYDamp Companion unter Windows starten (Tray-App mit Bridge). Doppelklick genuegt.
rem Braucht uv (https://docs.astral.sh/uv/); die Python-Pakete holt uv beim ersten Start selbst.
setlocal
where uvw >nul 2>nul
if errorlevel 1 (
  echo uv ist nicht installiert. Installieren mit:
  echo   winget install --id=astral-sh.uv -e
  echo oder:
  echo   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 ^| iex"
  echo Danach dieses Fenster schliessen und neu starten.
  pause
  exit /b 1
)
rem Beim allerersten Start laedt uv die Pakete - das kann eine Minute dauern.
start "" uvw run --script "%~dp0cydamp_tray.py" %*
