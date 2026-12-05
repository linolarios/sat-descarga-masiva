# -*- mode: python ; coding: utf-8 -*-
"""The Windows freeze of the standalone downloader: one ``SAT-Descargar.exe``.

Three decisions are structural, not stylistic:

- **onefile, not onedir.** An accountant's data root is *the folder the executable is
  in* (``cli/descargar.py`` reads ``Path(sys.executable).parent`` when frozen). With
  onedir, ``sys.executable`` lives beside ``_internal/`` inside the program folder, so
  the RFC folders would have to be nested there — and an update would wipe them. It is
  the only build shape in which "drop it next to your FIEL folders and double-click"
  is literally true.

  The costs are real and accepted: a ~45 MB executable, a few seconds of cold start
  while the catalogs unpack, and a higher unsigned-AV/SmartScreen hit rate. The real
  fix for the last one is code signing, not a different spec.

- **console, not windowed.** This program is a conversation: prompts, a numbered
  taxpayer list, ``getpass``, and a summary. A windowed build would have no stdin and
  no stdout, so the desktop build's ``console=False`` is exactly wrong here.

- **from the installed wheel, not from the checkout.** ``build-descargar.ps1`` installs
  the wheel into a clean virtualenv and freezes that, so the executable carries the
  same package the tests ran against.

GTK and Qt are excluded for the same reason as the desktop build: nothing in this
binary draws a window.
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all

#: Nothing in this binary reads package data of ``sat_descarga_masiva`` — the demo
#: assets and the desktop page belong to the window build. Collected nothing on
#: purpose, so the executable cannot grow a second reason to exist.
datas = []
binaries = []
hiddenimports = []

#: satcfdi opens a database **at import time**: ``satcfdi/catalogs/__init__.py`` does
#: ``sqlite3.connect(os.path.join(os.path.dirname(__file__), "catalogs.db"))`` at
#: module level. Importing ``satcfdi.pacs.sat`` (which ``open_sat_session`` does)
#: therefore imports the catalogs package, whether or not the download ever runs a
#: ``SELECT``. A freeze that ships the module but not its data dies on the accountant's
#: machine with ``sqlite3.OperationalError: unable to open database file`` — the exact
#: failure the first desktop build produced.
#:
#: So: collected whole, un-guarded (no ``try``), and never excluded or slimmed. Failing
#: loudly at build time is better than producing an executable that cannot start.
satcfdi_datas, satcfdi_binaries, satcfdi_hiddenimports = collect_all("satcfdi")
datas += satcfdi_datas
binaries += satcfdi_binaries
hiddenimports += satcfdi_hiddenimports

analysis = Analysis(
    [str(Path(SPECPATH) / "downloader_entry.py")],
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
        "webview",
        "pytest",
    ],
    noarchive=False,
)

pyz = PYZ(analysis.pure)

exe = EXE(
    pyz,
    analysis.scripts,
    analysis.binaries,
    analysis.datas,
    [],
    name="SAT-Descargar",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=str(Path(SPECPATH) / "downloader_version_info.txt"),
)
