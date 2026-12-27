# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for NegativeCutter — standalone executable
# Build: pyinstaller NegativeCutter.spec

import os
import sys
from pathlib import Path

# Ensure the plugin directory is on sys.path so filmcrop can be found
# PyInstaller executes the spec file via exec(), so __file__ is not available.
# Use sys.argv[0] which points to the spec file path during build.
plugin_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
root_src = os.path.join(os.path.dirname(plugin_dir), 'src')
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)
if root_src not in sys.path:
    sys.path.insert(0, root_src)

block_cipher = None
_target_arch = os.environ.get('PYI_TARGET_ARCH', None)

a = Analysis(
    ['detect_thumb.py'],
    pathex=[plugin_dir, root_src],
    binaries=[],
    datas=[],
    hiddenimports=[
        # filmcrop package
        'filmcrop',
        'filmcrop.detector',
        'filmcrop.preview',
        # canonical shared detection core
        'negativecutter_core',
        'negativecutter_core.detector',
        'negativecutter_core.rotation',
        'negativecutter_core.formats',
        'negativecutter_core.orientation',
        'negativecutter_core.medium_format',
        'negativecutter_core.errors',
        'negativecutter_core.dust',
        'negativecutter_core.hairs',
        'negativecutter_core.tilted_stripes',
        'negativecutter_core.lama_component',
        'negativecutter_core.polaroid',
        'negativecutter_core.multi_strip',
        'negativecutter_core.fff',
        # rawpy + LibRaw for DNG decoding
        'rawpy',
        # PIL image plugins (lazy-loaded, must be explicit for PyInstaller)
        'PIL.TiffImagePlugin',
        'PIL.JpegImagePlugin',
        'PIL.ImageDraw',
        'PIL.PngImagePlugin',
        'PIL.BmpImagePlugin',
        'PIL.GifImagePlugin',
        'PIL.WebPImagePlugin',
        'PIL.PpmImagePlugin',
        'PIL.PcxImagePlugin',
        'PIL.MpoImagePlugin',
        'PIL.IcnsImagePlugin',
        'PIL.IcoImagePlugin',
        'PIL.FliImagePlugin',
        'PIL.FpxImagePlugin',
        'PIL.FtexImagePlugin',
        'PIL.GbrImagePlugin',
        'PIL.ImImagePlugin',
        'PIL.ImtImagePlugin',
        'PIL.IptcImagePlugin',
        'PIL.McIdasImagePlugin',
        'PIL.MicImagePlugin',
        'PIL.MpegImagePlugin',
        'PIL.PalmImagePlugin',
        'PIL.PdfImagePlugin',
        'PIL.PixarImagePlugin',
        'PIL.PsdImagePlugin',
        'PIL.SgiImagePlugin',
        'PIL.SpiderImagePlugin',
        'PIL.SunImagePlugin',
        'PIL.TgaImagePlugin',
        'PIL.WalImageFile',
        'PIL.XbmImagePlugin',
        'PIL.XpmImagePlugin',
        'PIL.XVThumbImagePlugin',
        'PIL.DdsImagePlugin',
        'PIL.EpsImagePlugin',
        'PIL.FitsImagePlugin',
        'PIL.Hdf5StubImagePlugin',
        'PIL.BufrStubImagePlugin',
        'PIL.GribStubImagePlugin',
        'PIL.WmfImagePlugin',
        'PIL.TiffTags',
        # numpy submodules commonly needed at runtime
        'numpy.core._dtype_ctypes',
        'numpy.core._multiarray_umath',
        'numpy.core.arrayprint',
        'numpy.core.defchararray',
        'numpy.core.einsumfunc',
        'numpy.core.fromnumeric',
        'numpy.core.function_base',
        'numpy.core.getlimits',
        'numpy.core.multiarray',
        'numpy.core.numeric',
        'numpy.core.numerictypes',
        'numpy.core.overrides',
        'numpy.core.records',
        'numpy.core.shape_base',
        'numpy.core.umath',
        'numpy.lib.format',
        'numpy.lib.mixins',
        'numpy.lib.npyio',
        'numpy.lib.scimath',
        'numpy.lib.stride_tricks',
        'numpy.lib.user_array',
        'numpy.linalg.lapack_lite',
        'numpy.linalg._umath_linalg',
        'numpy.random._common',
        'numpy.random._bounded_integers',
        'numpy.random._generator',
        'numpy.random._mt19937',
        'numpy.random._pcg64',
        'numpy.random._philox',
        'numpy.random._sfc64',
        'numpy.random.bit_generator',
        'numpy.random.mtrand',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # Exclude heavy optional packages to keep binary small
        'tkinter',
        'matplotlib',
        'scipy',
        'pandas',
        'PyQt5',
        'PyQt6',
        'PySide2',
        'PySide6',
        'IPython',
        'jupyter',
        'notebook',
        'pytest',
        'unittest',
        'pydoc',
        'doctest',
        'optparse',
        # calendar is required by email.utils via the xml.sax / urllib chain.
        'ftplib',
        'smtplib',
        'xmlrpc',
        'idlelib',
        # Exclude packages pulled in by PyInstaller hooks but not used by detect_thumb
        'setuptools',
        'pydantic',
        'pydantic_core',
        'packaging',
        'yaml',
        'charset_normalizer',
        'defusedxml',
        'typing_extensions',
        'typing_inspection',
        'annotated_types',
        'mypy',
        'mypy_extensions',
        'altgraph',
        'macholib',
        'playwright',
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
    [],
    exclude_binaries=True,
    name='NegativeCutter',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=_target_arch,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    name='NegativeCutter'
)
