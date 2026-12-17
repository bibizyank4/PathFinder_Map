@echo off
setlocal
cd /d "%~dp0"
if not exist "runtime\python.exe" goto use_launcher
"runtime\python.exe" -B pathfinder_map.py %*
goto finish
:use_launcher
py -3 -c "import sys" >nul 2>&1
if errorlevel 1 goto use_python
py -3 pathfinder_map.py %*
goto finish
:use_python
python pathfinder_map.py %*
:finish
if errorlevel 1 pause
