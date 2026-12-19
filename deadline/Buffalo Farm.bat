@echo off
rem Buffalo Farm -- a simple view of the Deadline farm for artists.
rem Uses the Python that ships with the Deadline client, so nothing to install.
setlocal
set "DL=%DEADLINE_PATH%"
if "%DL%"=="" set "DL=C:\Program Files\Thinkbox\Deadline10\bin"
set "PYW=%DL%\python3\pythonw.exe"
if not exist "%PYW%" set "PYW=%DL%\python3\python.exe"
if not exist "%PYW%" (
  echo Could not find the Deadline client's Python in "%DL%\python3".
  echo Is the Deadline client installed on this machine?
  pause
  exit /b 1
)
start "" "%PYW%" "%~dp0buffalo_farm\server.py"
