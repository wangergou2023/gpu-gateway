@echo off
chcp 65001 >nul 2>&1
rem GPU Gateway launcher (Windows)
rem Usage: gateway.cmd start -Prod    (see gateway.ps1 for full options)
rem Double-click: runs "start" and pauses so you can read the output.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0gateway.ps1" %*
set "RC=%ERRORLEVEL%"
if "%~1"=="" (
  echo.
  echo Press any key to close this window...
  pause >nul
)
exit /b %RC%
