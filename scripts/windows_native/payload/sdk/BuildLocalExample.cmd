@echo off
setlocal
cd /d "%~dp0"
where cl >nul 2>nul
if errorlevel 1 (
  echo Open an x64 Native Tools Command Prompt for Visual Studio first.
  pause
  exit /b 1
)
cl /nologo /EHsc /std:c++17 /O2 /MT /utf-8 local_example.cpp algolib_local.lib /Felocal_example.exe
set "A2A_BUILD_EXIT=%ERRORLEVEL%"
pause
exit /b %A2A_BUILD_EXIT%
