# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for the standalone dust app.
# Build: pyinstaller NegativeCutterDust.spec --clean

import os
import sys

spec_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
root = os.path.dirname(spec_dir)
app_dir = os.path.join(root, 'APP')
src_dir = os.path.join(root, 'src')
for path in (spec_dir, app_dir, src_dir):
    if path not in sys.path:
        sys.path.insert(0, path)

icon_path = os.path.join(app_dir, 'NegativeCutter.icns')
if not os.path.isfile(icon_path):
    raise FileNotFoundError(f'Missing application icon: {icon_path}')

block_cipher = None

a = Analysis(
    [os.path.join(spec_dir, 'main.py')],
    pathex=[spec_dir, app_dir, src_dir, root],
    binaries=[],
    datas=[],
    hiddenimports=[
        'dust_app',
        'dust_app.canvas',
        'dust_app.window',
        'negativecutter_core',
        'negativecutter_core.dust',
        'negativecutter_core.tilted_stripes',
        'negativecutter_core.lama_component',
        'negativecutter_core.errors',
        'shared_ui',
        'shared_ui.theme',
        'shared_ui.style_sheet',
        'shared_ui.logo',
        'PyQt6',
        'PyQt6.QtCore',
        'PyQt6.QtGui',
        'PyQt6.QtWidgets',
        'PyQt6.sip',
        'PyQt6.QtDBus',
        'cv2',
        'numpy',
        'numpy.core._multiarray_umath',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter', 'matplotlib', 'scipy', 'pandas',
        'PyQt5', 'PySide2', 'PySide6', 'IPython', 'jupyter', 'pytest',
        'unittest', 'pydoc', 'doctest', 'rawpy', 'filmcrop',
        'negativecutter_core.detector', 'negativecutter_core.polaroid',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

target_arch = os.environ.get('PYI_TARGET_ARCH') or None

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='NegativeCutterDust',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=(sys.platform == 'darwin'),
    icon=os.environ.get('NEGATIVECUTTER_ICON_ICO') or None,
    target_arch=target_arch,
    codesign_identity=None,
    entitlements_file=None,
    contents_directory='_internal',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='NegativeCutterDust',
)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name='NegativeCutter Dust.app',
        icon=icon_path,
        bundle_identifier='io.negativecutter.dust',
        info_plist={
            'CFBundleName': 'NegativeCutter Dust',
            'CFBundleDisplayName': 'NegativeCutter Dust',
            'CFBundleShortVersionString': '2.5.0',
            'CFBundleVersion': '2.5.0',
            'NSHighResolutionCapable': True,
            'LSMinimumSystemVersion': os.environ.get('NEGATIVECUTTER_MIN_MACOS_VERSION', '14.0'),
        },
    )
