@echo off
rem Jarvis Workbench launcher: Electron shell first, Edge app window as fallback.
rem Keep this file ASCII-only: cmd.exe parses .cmd in the OEM code page.
chcp 65001 >nul
cd /d "%~dp0"
rem Some environments (an Electron-based terminal) export ELECTRON_RUN_AS_NODE=1,
rem which turns Electron into plain Node and opens no window. Clear it first.
set "ELECTRON_RUN_AS_NODE="
set "NODE_OPTIONS="
if exist "node_modules\electron\dist\electron.exe" (
  start "" "node_modules\electron\dist\electron.exe" .
  exit /b 0
)
echo Electron is not installed; falling back to the Edge app window...
powershell -NoProfile -ExecutionPolicy Bypass -File "tools\launch-fallback.ps1"
