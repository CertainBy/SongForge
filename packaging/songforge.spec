# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir spec producing SongForge.exe (GUI) + SongForgeWorker.exe (headless helper).

Both executables share the same ``_internal`` runtime directory, keeping the portable
Windows x64 folder compact while ensuring the Worker and Whisper subprocesses have real
Windows C stdio pipes (no console window flash when launched with CREATE_NO_WINDOW).
"""

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / "src"
BASE_DLLS = Path(sys.base_prefix) / "DLLs"

EXCLUDES = [
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQuick3D",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DLogic",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtGraphs",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtBluetooth",
    "PySide6.QtLocation",
    "PySide6.QtPositioning",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSerialBus",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtNfc",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtSpatialAudio",
    "PySide6.QtStateMachine",
    "PySide6.QtTextToSpeech",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtVirtualKeyboard",
    "mutagen",
    "tkinter",
    "pytest",
    "ruff",
]

hidden_imports = (
    collect_submodules("songforge")
    + ["onnxruntime", "onnxruntime.capi._pybind_state", "soundfile"]
)

# Pin CPython's own DLLs (especially OpenSSL 3.5.x) so PyInstaller never picks stale
# libssl/libcrypto DLLs from unrelated PATH tools like MySQL or Anaconda.
PINNED_CPYTHON_DLLS = ("libssl-3-x64.dll", "libcrypto-3-x64.dll", "libffi-8.dll", "sqlite3.dll")
pinned_lower = {name.lower() for name in PINNED_CPYTHON_DLLS}

binaries = []
for dll_name in PINNED_CPYTHON_DLLS:
    candidate = BASE_DLLS / dll_name
    if candidate.is_file():
        binaries.append((str(candidate), "."))
binaries += collect_dynamic_libs("onnxruntime")

datas = []
datas += collect_data_files("onnxruntime", includes=["**/*.dll", "**/*.pyd"])
datas += collect_data_files("certifi")

a = Analysis(
    [str(SRC / "songforge" / "app.py")],
    pathex=[str(SRC)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
)

# Strip duplicate PATH-discovered copies of pinned CPython DLLs, and exclude
# unused or GPL-only Qt plugins/DLLs (e.g. QtVirtualKeyboard, QtPdf, QML/Quick).
DISALLOWED_QT_FILES = {
    "qtvirtualkeyboardplugin.dll",
    "qt6virtualkeyboard.dll",
    "qt6qml.dll",
    "qt6qmlmeta.dll",
    "qt6qmlmodels.dll",
    "qt6qmlworkerscript.dll",
    "qt6quick.dll",
    "qt6opengl.dll",
    "qpdf.dll",
    "qt6pdf.dll",
    "qt6multimediawidgets.dll",
    "qtmultimediawidgets.pyd",
}


def _keep_bundle_entry(dest_name: str, src_path: str) -> bool:
    name = Path(dest_name).name.lower()
    if name in DISALLOWED_QT_FILES:
        return False
    if name.startswith("qt_help_") and name.endswith(".qm"):
        return False
    if name in pinned_lower and Path(src_path).resolve().parent != BASE_DLLS.resolve():
        return False
    return True


a.binaries = [
    entry for entry in a.binaries if _keep_bundle_entry(entry[0], entry[1])
]
a.datas = [
    entry for entry in a.datas if _keep_bundle_entry(entry[0], entry[1])
]

pyz = PYZ(a.pure)

# 1. Clean windowed desktop GUI executable
gui_exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SongForge",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)

# 2. Console-subsystem helper executable sharing the same _internal/ folder
#    (launched invisibly via CREATE_NO_WINDOW / QProcess for --worker and --whisper-child)
worker_exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SongForgeWorker",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    gui_exe,
    worker_exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="SongForge",
)
