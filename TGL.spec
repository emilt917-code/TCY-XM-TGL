# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

# vendor 为公开媒体程序，不含用户数据；缺失由 build_win.bat 硬门禁拦截。
vendor_binaries = [(str(p), 'vendor') for p in Path('vendor').glob('*')
                   if p.is_file() and p.suffix.lower() in ('.exe', '.dll')]
vendor_licenses = [(str(p), 'vendor/licenses') for p in Path('vendor/licenses').glob('*') if p.is_file()]

a = Analysis(
    ['run.py'],
    pathex=[],
    binaries=vendor_binaries,
    datas=[('tgl/web/templates', 'tgl/web/templates'), ('tgl/web/static', 'tgl/web/static'), ('CHANGELOG.md', '.')] + vendor_licenses,
    hiddenimports=['psutil'],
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
    name='TGL',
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
