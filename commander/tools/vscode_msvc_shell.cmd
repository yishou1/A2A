@echo off
setlocal
set "A2A_VSROOT=%VSINSTALLDIR%"
if defined A2A_VSROOT if exist "%A2A_VSROOT%\Common7\Tools\VsDevCmd.bat" goto activate
set "A2A_VSROOT="
set "A2A_VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if exist "%A2A_VSWHERE%" for /f "usebackq delims=" %%I in (`"%A2A_VSWHERE%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "A2A_VSROOT=%%I"
if not defined A2A_VSROOT set "A2A_VSROOT=%ProgramFiles(x86)%\Microsoft Visual Studio\2022\BuildTools"
if exist "%A2A_VSROOT%\Common7\Tools\VsDevCmd.bat" goto activate
echo Could not locate the Visual Studio x64 build tools. Check VSINSTALLDIR. 1>&2
exit /b 1

:activate
call "%A2A_VSROOT%\Common7\Tools\VsDevCmd.bat" -arch=x64
if errorlevel 1 exit /b %errorlevel%
cmd /k
