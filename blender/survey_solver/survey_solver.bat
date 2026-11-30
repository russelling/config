@echo off
rem Survey Solver, the app: starts the release current.txt names (a .blend dropped on this opens it). written by tools/deploy.py.
setlocal
set /p RELEASE=<"%~dp0current.txt"
cd /d "%~dp0releases\%RELEASE%"
start "" ".venv\Scripts\pythonw.exe" -m app %*
