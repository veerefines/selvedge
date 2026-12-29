@echo off
rem Starts Selvedge on Windows and opens it in your browser. Close this window to stop it.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Run setup.cmd first.
  pause
  exit /b 1
)
set SELVEDGE_OPEN=1
.venv\Scripts\python.exe app.py
if errorlevel 1 pause
