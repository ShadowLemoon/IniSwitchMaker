# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

_REPO_ROOT = Path(SPECPATH).resolve().parent
_LOCALES_ROOT = _REPO_ROOT / 'locales'
_LOCALE_DATAS = [
    (
        str(mo_path),
        str(Path('locales') / mo_path.relative_to(_LOCALES_ROOT).parent),
    )
    for mo_path in sorted(_LOCALES_ROOT.glob('*/LC_MESSAGES/*.mo'))
]


a = Analysis(
    ['../main.py'],
    pathex=[],
    binaries=[],
    datas=_LOCALE_DATAS,
    hiddenimports=['PIL.DdsImagePlugin'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='IniSwitchMaker',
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
)
