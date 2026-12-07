@echo off
setlocal
cd /d "%~dp0"
if /i "%~1"=="--host-only" goto host_only
if not exist "data\validation" mkdir "data\validation"
echo Checking the complete local system. Start.cmd must be running first.
"%~dp0runtime\python\python.exe" -X utf8 -u -B "%~dp0tools\verify_win7_machine.py" > "data\validation\verify-console.log" 2>&1
set "verify_exit=%errorlevel%"
type "data\validation\verify-console.log"
echo.
echo Report: data\validation\win7-machine-check.json
pause
exit /b %verify_exit%

:host_only
"%~dp0runtime\python\python.exe" -X utf8 -u -B "%~dp0tools\verify_win7_machine.py" --host-only
exit /b %errorlevel%
