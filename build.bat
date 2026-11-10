@echo off
rem Build a standalone Artair.exe. Run this once on a Windows machine.
python -m pip install --upgrade pyinstaller pywebview pillow bleak rns lxmf
python -m PyInstaller --clean --noconfirm artair.spec
echo.
echo Done. Artair.exe is in the dist folder.
pause
