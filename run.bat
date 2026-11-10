@echo off
rem Artair. Pass a source if auto-detect picks the wrong device, for example:
rem   run.bat --source COM5
python "%~dp0artair.py" %*
pause
