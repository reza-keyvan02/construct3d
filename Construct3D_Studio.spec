# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

block_cipher = None

_datas = [
    ('app_ui.html', '.'),
    ('template.html', '.'),
    ('config.example.json', '.'),
]
if Path('config.json').exists():
    _datas.append(('config.json', '.'))
if Path('assets/logo.jpg').exists():
    _datas.append(('assets/logo.jpg', 'assets'))

a = Analysis(
    ['app.py'],
    pathex=['.'],
    binaries=[
        ('tools/libredwg/dwg2dxf.exe', 'tools/libredwg'),
        ('tools/libredwg/libredwg-0.dll', 'tools/libredwg'),
        ('tools/libredwg/libiconv-2.dll', 'tools/libredwg'),
        ('tools/libredwg/libpcre2-8-0.dll', 'tools/libredwg'),
        ('tools/libredwg/libpcre2-16-0.dll', 'tools/libredwg'),
    ],
    datas=_datas,
    hiddenimports=[
        'build_3d_html',
        'ezdxf',
        'ezdxf.colors',
        'ezdxf.render',
        'trimesh',
        'trimesh.exchange.gltf',
        'trimesh.exchange.obj',
        'trimesh.exchange.stl',
        'trimesh.exchange.ply',
        'numpy',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter',
        '_tkinter',
        'matplotlib',
        'scipy',
        'pandas',
        'pytest',
        'IPython',
        'PyQt5',
        'PyQt6',
        'PySide6',
        'wx',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='Construct3D_Studio',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
