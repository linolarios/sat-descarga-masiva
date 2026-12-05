# -*- mode: python ; coding: utf-8 -*-
"""The Windows onedir freeze: the app, its runtime data, and nothing that draws a window but
Edge WebView2.

Two decisions are structural, not stylistic:

- **onedir, never onefile.** A onefile build unpacks itself into a temporary directory on
every launch: it starts slower, antivirus products flag the self-extracting stub far more
often, and the unpacked copy is a second place the application could be reading its page
from. The installer copies a directory; the freeze produces one.

- **from the installed wheel, not from the checkout.** ``sat_descarga_masiva.desktop._assets``
is package data, so a build that froze the source tree would still need the repository at
run time. ``build.ps1`` installs the wheel into a clean virtualenv and runs this spec against
*that*, which is what makes the frozen app carry the same bytes the wheel does.

GTK and Qt are excluded on purpose: ``platform_backend.select_backend`` answers
``edgechromium`` on ``win32``, so the WebView2 backend is the only one this build can use and
shipping a second toolkit would be ~100 MB of surface nobody can reach.
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files

#: The one place the page comes from: package data collected from the installed package.
datas = collect_data_files("sat_descarga_masiva")
binaries = []
hiddenimports = []

#: pywebview's Windows backend is pythonnet + the WebView2 .NET assemblies it ships inside
#: its own package. All three are collected whole (data, binaries, submodules) because a
#: missing ``webview/lib`` DLL fails only at run time, on a machine that is not this one.
for package in ("webview", "pythonnet", "clr_loader"):
    try:
        package_datas, package_binaries, package_hiddenimports = collect_all(package)
    except Exception:  # a spec inspected on Linux need not have a Windows-only package
        continue
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hiddenimports

analysis = Analysis(
    [str(Path(SPECPATH) / "entry.py")],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "gi",
        "PyQt5",
        "PyQt6",
        "PySide2",
        "PySide6",
        "qtpy",
        "tkinter",
        "pytest",
    ],
    noarchive=False,
)

pyz = PYZ(analysis.pure)

exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="SAT-Descarga-Masiva",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=str(Path(SPECPATH) / "version_info.txt"),
)

collection = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    name="SAT-Descarga-Masiva",
)
