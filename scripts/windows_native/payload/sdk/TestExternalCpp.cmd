@echo off
setlocal
cd /d "%~dp0"
set "A2A_EXIT=1"
if not exist "external_cpp_client.exe" (
    echo external_cpp_client.exe is missing. Run BuildExternalCpp.cmd first.
    goto done
)
echo Calling the ONNX algorithm...
external_cpp_client.exe 127.0.0.1 8088 request_onnx.json
set "A2A_EXIT=%ERRORLEVEL%"
if not "%A2A_EXIT%"=="0" goto done
echo.
echo Calling the Python algorithm through the same HTTP interface...
external_cpp_client.exe 127.0.0.1 8088 request_python.json
set "A2A_EXIT=%ERRORLEVEL%"
:done
echo.
echo Client exit code: %A2A_EXIT%
pause
exit /b %A2A_EXIT%
