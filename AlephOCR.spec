# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

root = Path(SPECPATH)
assets = root / 'release-stage' / 'assets'
tesseract_names = {p.name.lower() for p in (assets / 'tesseract').glob('*') if p.is_file()}

EXCLUDES = [
    'numpy',
    'PySide6.QtNetwork',
    'PySide6.QtSvg',
    'PySide6.QtQml',
    'PySide6.QtQuick',
    'PySide6.QtOpenGL',
    'PIL._avif',
    'PIL.AvifImagePlugin',
    'PIL._imagingtk',
    'PIL._imagingcms',
    'tkinter',
    'unittest',
    'pydoc',
    'doctest',
]

a = Analysis(
    [str(root / 'aleph' / 'app.py')],
    pathex=[str(root / 'aleph')],
    binaries=[],
    datas=[(str(assets), 'assets')] + collect_data_files('pypdfium2') + collect_data_files('pypdfium2_raw'),
    hiddenimports=['ui.settings', 'ocr.script_classifier', 'ocr.segmentation', 'update_check'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=1,
)


def _keep_binary(entry):
    dest = entry[0].replace('\\', '/')
    low = dest.lower()
    name = Path(dest).name.lower()
    # Avoid duplicating Tesseract's bundled DLLs at the _internal root.
    if '/' not in dest and name in tesseract_names:
        return False
    # Exclude Windows ICU shim + heavy unused Qt/PIL binaries.
    if name in {
        'icuuc.dll', 'icudt78.dll',
        'opengl32sw.dll',
        'qt6network.dll', 'qtnetwork.pyd',
        'qt6svg.dll', 'qtsvg.pyd',
        'qdirect2d.dll', 'qminimal.dll',
    }:
        return False
    if name.startswith(('_avif', '_imagingtk', '_imagingcms')):
        return False
    if '/plugins/tls/' in low or '/plugins/networkinformation/' in low or '/plugins/iconengines/' in low:
        return False
    if '/plugins/imageformats/' in low and name != 'qico.dll':
        return False
    return True


def _keep_data(entry):
    dest = entry[0].replace('\\', '/').lower()
    if '/translations/' in dest and dest.endswith('.qm'):
        return any(dest.endswith(suffix) for suffix in ('_he.qm', '_fr.qm', '_en.qm'))
    return True


a.binaries = [entry for entry in a.binaries if _keep_binary(entry)]
a.datas = [entry for entry in a.datas if _keep_data(entry)]

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='AlephOCR',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=str(root / 'version_info.txt'),
    icon=[str(assets / 'app.ico')],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    name='AlephOCR',
)
