# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec file for GeoSetter Lite
Creates a standalone macOS application bundle
"""

import os
from pathlib import Path

block_cipher = None

# Get the project root directory
project_root = os.path.abspath('.')

# Read version from package __init__.py
def get_version():
    init_file = Path(project_root) / 'geosetter_lite' / '__init__.py'
    with open(init_file, 'r') as f:
        for line in f:
            if line.startswith('__version__'):
                return line.split('=')[1].strip().strip('"').strip("'")
    return '0.0.0'

VERSION = get_version()

# Collect all geosetter_lite package files
def get_webengine_helper_datas():
    """Locate QtWebEngineProcess.app helper from the installed PySide6 package.

    PyInstaller's PySide6 hook does not place the WebEngine helper process
    where Qt looks for it on macOS (QtWebEngineCore.framework/Helpers, which
    resolves to Versions/Current/Helpers -> Versions/A/Helpers). Without it,
    the app aborts at startup with 'Qt WebEngine Process ... could not find it'.
    We copy it explicitly into Versions/A/Helpers inside the bundled framework.

    The same applies to the WebEngine resource files (icudtl.dat, *.pak, locales):
    the hook drops them under Versions/Resources/Resources/ but Qt resolves the
    framework's Resources symlink to Versions/A/Resources, so we copy them there.
    """
    datas = []
    try:
        import PySide6
        pyside6_dir = os.path.dirname(PySide6.__file__)
        framework = os.path.join(pyside6_dir, 'Qt', 'lib', 'QtWebEngineCore.framework')
        # Helper process: QtWebEngineCore.framework/Helpers -> Versions/Current/Helpers
        helper_app = os.path.join(framework, 'Helpers', 'QtWebEngineProcess.app')
        if os.path.isdir(helper_app):
            datas.append((
                helper_app,
                'PySide6/Qt/lib/QtWebEngineCore.framework/Versions/A/Helpers/QtWebEngineProcess.app',
            ))
        # Resource files: QtWebEngineCore.framework/Resources -> Versions/Current/Resources
        webengine_resources = os.path.join(framework, 'Resources')
        if os.path.isdir(webengine_resources):
            datas.append((
                webengine_resources,
                'PySide6/Qt/lib/QtWebEngineCore.framework/Versions/A/Resources',
            ))
    except ImportError:
        pass
    return datas

def get_c2pa_native():
    """Collect the c2pa native extension (datas/binaries/hiddenimports).

    c2pa-python ships a compiled native library; without collecting it the
    packaged app fails at runtime when importing c2pa.
    """
    try:
        from PyInstaller.utils.hooks import collect_all
        return collect_all('c2pa')
    except Exception:
        return ([], [], ['c2pa'])


c2pa_datas, c2pa_binaries, c2pa_hiddenimports = get_c2pa_native()

a = Analysis(
    ['main.py'],
    pathex=[project_root],
    binaries=c2pa_binaries,
    datas=[
        # Include data directory with CSV files
        ('data/world_locations.csv', 'data'),
        ('data/README.md', 'data'),
        # Official Content Credentials icon (badge artwork source)
        ('geosetter_lite/resources/content_credentials_icon.svg',
         'geosetter_lite/resources'),
    ] + get_webengine_helper_datas() + c2pa_datas,
    hiddenimports=[
        'PySide6.QtCore',
        'PySide6.QtGui',
        'PySide6.QtWidgets',
        'PySide6.QtWebEngineWidgets',
        'PySide6.QtWebChannel',
        'PIL._imaging',
        # UI components
        'geosetter_lite.ui',
        'geosetter_lite.ui.main_window',
        'geosetter_lite.ui.map_panel',
        'geosetter_lite.ui.map_widget',
        'geosetter_lite.ui.metadata_editor',
        'geosetter_lite.ui.quick_edit_dialog',
        'geosetter_lite.ui.geocoding_dialog',
        'geosetter_lite.ui.geolocation_dialog',
        'geosetter_lite.ui.similarity_dialog',
        'geosetter_lite.ui.settings_dialog',
        'geosetter_lite.ui.progress_dialog',
        'geosetter_lite.ui.rename_dialog',
        'geosetter_lite.ui.table_delegates',
        'geosetter_lite.ui.error_dialog',
        'geosetter_lite.ui.directory_toolbar',
        'geosetter_lite.ui.date_time_shift_dialog',
        'geosetter_lite.ui.rotate_dialog',
        # Services
        'geosetter_lite.services',
        'geosetter_lite.services.exiftool_service',
        'geosetter_lite.services.jpegtran_lossless',
        'geosetter_lite.services.location_database',
        'geosetter_lite.services.reverse_geocoding_service',
        'geosetter_lite.services.file_scanner',
        'geosetter_lite.services.ai_service',
        'geosetter_lite.services.c2pa_service',
        'geosetter_lite.ui.content_credentials',
        # Models
        'geosetter_lite.models',
        'geosetter_lite.models.image_model',
        # Core
        'geosetter_lite.core',
        'geosetter_lite.core.config',
        'geosetter_lite.core.utils',
        # Resources
        'geosetter_lite.resources.resources_rc',
    ] + c2pa_hiddenimports + ['cryptography'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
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
    name='GeoSetter Lite',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='GeoSetter Lite',
)

app = BUNDLE(
    coll,
    name='GeoSetter Lite.app',
    icon='icon/geosetter_lite.icns',
    bundle_identifier='com.asaintsever.geosetter-lite',
    version=VERSION,
    info_plist={
        'NSPrincipalClass': 'NSApplication',
        'NSHighResolutionCapable': True,
        'NSRequiresAquaSystemAppearance': False,
        'CFBundleDisplayName': 'GeoSetter Lite',
        'CFBundleGetInfoString': 'Image geotagging and metadata editor',
        'CFBundleName': 'GeoSetter Lite',
        'CFBundleShortVersionString': VERSION,
        'CFBundleVersion': VERSION,
    },
)
