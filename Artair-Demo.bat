@echo off
rem Same launcher, but with fake traffic and a separate database, so
rem experimenting never touches your real mesh history.
cd /d "%~dp0"
where python >nul 2>&1 && set PY=python
if not defined PY (where py >nul 2>&1 && set PY=py)
if not defined PY (where python3 >nul 2>&1 && set PY=python3)
if not defined PY (
  echo Python was not found. Install it from python.org and tick
  echo "Add python.exe to PATH", then run this again.
  pause
  exit /b 1
)
%PY% artair.py --source demo --source demo-meshcore --source demo-js8 --source demo-tak --source demo-noaa --source demo-sensors --source demo-pat --source demo-rf --data demodata %*
pause
