@echo off
setlocal
where cl >nul 2>nul
if errorlevel 1 exit /b 1
pushd "%~dp0source"
cl /nologo /EHsc /utf-8 /O2 /std:c++14 /MT /W4 /WX /D_WIN32_WINNT=0x0601 /DWINVER=0x0601 /I. /Ioptional /Ioptional\third_party weapon_strike_cli.cpp WeaponStrikeSolver.cpp /Fe:..\weapon_strike_native.exe /link /SUBSYSTEM:CONSOLE,6.01
set "BUILD_RESULT=%ERRORLEVEL%"
popd
exit /b %BUILD_RESULT%
