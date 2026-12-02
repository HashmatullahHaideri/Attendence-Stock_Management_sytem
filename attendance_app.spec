# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec - one-folder build of Attendance Manager.
#   Build:  python -m PyInstaller --noconfirm --clean attendance_app.spec
#   Output: dist\AttendanceManager\AttendanceManager.exe
from pathlib import Path

ROOT = Path(SPECPATH)
RESOURCES = ROOT / "app" / "resources"

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    # Stylesheet and icons are read at runtime via app.config.resource_path().
    datas=[(str(RESOURCES), "app/resources")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Keep the bundle small: none of these are used.
    excludes=[
        "tkinter",
        "matplotlib",
        "numpy",
        "PIL",
        "PyQt5.QtWebEngine",
        "PyQt5.QtWebEngineCore",
        "PyQt5.QtWebEngineWidgets",
        "PyQt5.QtQml",
        "PyQt5.QtQuick",
        "PyQt5.QtMultimedia",
        "PyQt5.QtBluetooth",
        "PyQt5.QtNetwork",
        "PyQt5.QtSql",
        "PyQt5.QtTest",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="AttendanceManager",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # windowed app, no console window
    icon=str(RESOURCES / "icon.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="AttendanceManager",
)
