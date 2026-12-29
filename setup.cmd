@echo off
rem Sets Selvedge up on Windows. Double-click it, or run it in a terminal. setup.ps1 says what it does.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
set result=%errorlevel%
if not defined CI pause
exit /b %result%
