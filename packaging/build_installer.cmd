@echo off
rem Build the Windows installer (GPU Gateway).
rem Usage: packaging\build_installer.cmd [-SkipFrontend] [-SkipPyInstaller] [-SkipInstaller]
rem Double-click: runs the full build and keeps the window open at the end.
chcp 65001 >nul 2>&1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0build_installer.ps1" %*
set "RC=%ERRORLEVEL%"
if "%~1"=="" (
  echo.
  echo Build finished with exit code %RC%.
  pause
)
exit /b %RC%
