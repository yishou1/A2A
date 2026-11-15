@echo off
setlocal
cd /d "%~dp0"
"%~dp0runtime\python\python.exe" -X utf8 -u -B "%~dp0tools\launcher.py" self-test
set "A2A_EXIT=%ERRORLEVEL%"
pause
exit /b %A2A_EXIT%
