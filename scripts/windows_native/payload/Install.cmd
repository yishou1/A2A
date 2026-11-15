@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\Install.ps1"
set "A2A_EXIT=%ERRORLEVEL%"
pause
exit /b %A2A_EXIT%
