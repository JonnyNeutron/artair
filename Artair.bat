@echo off
rem ============================================================
rem  Artair launcher
rem
rem  Starts the SDR receiver, waits, then starts the dashboard
rem  and opens the browser.
rem
rem  There is no python auto-detection here. The version that
rem  tried three names had a parenthesis quirk that made the
rem  launcher exit silently between the two windows. If you ever
rem  move to a machine where "python" is not the right name,
rem  change the PY line below to "py" or "python3".
rem ============================================================

set RECEIVER=C:\sdr\receiver.bat
set PY=python

rem Your Meshtastic node. Change if Windows assigns a new port.
set NODE=COM3

rem ------------------------------------------------------------

cd /d "%~dp0"

if exist "%RECEIVER%" (
  echo Starting the SDR receiver...
  start "Artair receiver" cmd /k "%RECEIVER%"
) else (
  echo No receiver script at %RECEIVER%, starting the dashboard only.
  echo Artair-Full.bat runs the SDR and Direwolf without one.
)

rem The dongle takes a few seconds to tune and Direwolf needs to
rem claim port 8001 before the dashboard tries to connect.
timeout /t 8 /nobreak >nul

echo Starting the dashboard...
start "Artair dashboard" cmd /k "%PY% artair.py --data livedata --source %NODE% --source kiss-tcp:127.0.0.1:8001"

timeout /t 3 /nobreak >nul
start http://localhost:8711/

echo.
echo Two windows opened: the receiver and the dashboard.
echo Close them both to shut everything down.
echo.
timeout /t 4 >nul