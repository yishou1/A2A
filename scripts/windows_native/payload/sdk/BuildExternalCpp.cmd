@echo off
setlocal
cd /d "%~dp0"
set "A2A_EXIT=1"
set "A2A_VSROOT="
if exist "%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" (
    for /f "usebackq delims=" %%I in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "A2A_VSROOT=%%I"
)
if not defined A2A_VSROOT goto compile
call "%A2A_VSROOT%\VC\Auxiliary\Build\vcvars64.bat"
if errorlevel 1 goto done
:compile
where cl.exe >nul 2>nul
if errorlevel 1 (
    echo MSVC was not found. Run this script from an x64 Native Tools Command Prompt.
    goto done
)
cl.exe /nologo /EHsc /std:c++17 /O2 /MT /utf-8 external_cpp_client.cpp /Foexternal_cpp_client.obj /Feexternal_cpp_client.exe winhttp.lib
set "A2A_EXIT=%ERRORLEVEL%"
:done
pause
exit /b %A2A_EXIT%
