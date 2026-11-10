# PyInstaller spec for Artair. Build with:  pyinstaller artair.spec
import sys

block_cipher = None

# Reticulum loads its interface drivers by name at run time, so PyInstaller
# cannot see them. Pull them in when they are installed; build without them
# when they are not, and the rns port just explains what to install.
extra = []
try:
    from PyInstaller.utils.hooks import collect_submodules
    for pkg in ('RNS', 'LXMF', 'bleak'):
        try:
            __import__(pkg)
            extra += collect_submodules(pkg)
        except ImportError:
            pass
except ImportError:
    pass

a = Analysis(
    ['artair.py'],
    pathex=['.', 'vendor'],
    binaries=[],
    datas=[('web', 'web'), ('artair/same_fips.csv', 'artair')],
    hiddenimports=['serial', 'serial.tools.list_ports', 'webview', 'PIL', 'PIL.Image', 'PIL.ImageDraw'] + extra,
    hookspath=[],
    runtime_hooks=[],
    excludes=['tkinter', 'pydoc_data'],
    cipher=block_cipher,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz, a.scripts, a.binaries, a.zipfiles, a.datas, [],
    name='Artair',
    debug=False,
    strip=False,
    upx=True,
    runtime_tmpdir=None,
    # console=False hides the black window. Flip it to True if you are
    # chasing a startup problem and want to see the error text.
    console=False,
    icon='artair.ico' if sys.platform.startswith('win') else None,
)
