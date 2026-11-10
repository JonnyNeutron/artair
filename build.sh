#!/bin/sh
# Build a standalone Artair for whatever machine you run this on.
set -e
python3 -m pip install --upgrade pyinstaller pywebview pillow bleak rns lxmf
python3 -m PyInstaller --clean --noconfirm artair.spec
echo
echo "Done. Your program is in dist/"
