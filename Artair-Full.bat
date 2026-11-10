@echo off
rem ============================================================
rem  Artair full stack launcher
rem
rem  Starts the SDR receiver and the dashboard together, then
rem  opens the browser. Close either window to stop that half.
rem
rem  If your paths differ, edit the lines below and nothing
rem  else. Everything after them is plumbing.
rem ============================================================

set RTLFM=C:\sdr\rtl_fm.exe
set DIREWOLF=C:\direwolf\direwolf-1.8.1-a231971_x86_64\direwolf.exe
set DWCONF=C:\direwolf\sdr.conf
rem Artair itself: the folder this file is in.
set ARTAIR=%~dp0

rem The radio settings that finally worked. Gain 40 matters: too
rem low and nothing decodes, too high and strong signals distort.
set FREQ=144.39M
set GAIN=40
set RATE=24000

rem Your Meshtastic node. Change if Windows assigns a new port.
set NODE=COM3

rem ------------------------------------------------------------

echo Clearing any leftovers from a previous run...
taskkill /F /IM rtl_fm.exe >nul 2>&1
taskkill /F /IM direwolf.exe >nul 2>&1

if not exist "%RTLFM%" (
  echo.
  echo Could not find rtl_fm at: %RTLFM%
  echo Edit the RTLFM line at the top of this file.
  pause
  exit /b 1
)
if not exist "%DIREWOLF%" (
  echo.
  echo Could not find direwolf at: %DIREWOLF%
  echo Edit the DIREWOLF line at the top of this file.
  echo Direwolf unzips into a folder with a version number in the
  echo name, so yours may differ after an update.
  pause
  exit /b 1
)

echo Starting the SDR receiver...
rem Command Prompt, not PowerShell: PowerShell corrupts the audio
rem going through the pipe and Direwolf never starts.
start "Artair receiver" cmd /k ""%RTLFM%" -f %FREQ% -M fm -s %RATE% -g %GAIN% - ^| "%DIREWOLF%" -c "%DWCONF%" -r %RATE% -D 1 -"

rem Give Direwolf a moment to claim port 8001 before Artair knocks.
timeout /t 4 /nobreak >nul

echo Starting the dashboard...
cd /d "%ARTAIR%"

where python >nul 2>&1 && set PY=python
if not defined PY (where py >nul 2>&1 && set PY=py)
if not defined PY (
  echo Python was not found. Install from python.org and tick
  echo "Add python.exe to PATH".
  pause
  exit /b 1
)

start "Artair dashboard" cmd /k "%PY% artair.py --data livedata --source %NODE% --source kiss-tcp:127.0.0.1:8001"

timeout /t 3 /nobreak >nul
start http://localhost:8711/

echo.
echo Two windows opened: the receiver and the dashboard.
echo Close them both to shut everything down.
echo.
timeout /t 4 >nul
