@echo off
rem ============================================================
rem  Install Artair on Windows: run this once.
rem
rem  1. Installs the optional Python packages (own window,
rem     Bluetooth, Reticulum, vector maps).
rem  2. Makes my-setup.txt from the example if you have none.
rem  3. Puts an Artair icon on your desktop.
rem
rem  After that, the desktop icon is all you need. Edit
rem  my-setup.txt to choose which radios Artair starts.
rem ============================================================
cd /d "%~dp0"
where python >nul 2>&1 && set PY=python
if not defined PY (where py >nul 2>&1 && set PY=py)
if not defined PY (
  echo Python was not found. Install it from python.org and tick
  echo "Add python.exe to PATH", then run this again.
  pause
  exit /b 1
)
echo Installing optional packages...
%PY% -m pip install --user --upgrade -r requirements-optional.txt
if not exist my-setup.txt copy my-setup.example.txt my-setup.txt >nul
echo Making the desktop icon...
%PY% artair.py --make-shortcut
echo.
echo Done. Use the Artair icon on your desktop.
echo To change which radios it starts, edit my-setup.txt in this folder.
pause
