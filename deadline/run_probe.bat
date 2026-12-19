@echo off
rem Runs the read-only Deadline probe. Changes nothing on the farm.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0probe_deadlinecommand.ps1"
pause
