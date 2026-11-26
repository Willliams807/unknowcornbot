# -*- mode: python ; coding: utf-8 -*-

import ssl
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules


hidden_imports = [
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
]
hidden_imports += collect_submodules("telegram")

bundled_data = [
    ("dashboard.html", "."),
    ("setup.html", "."),
    ("train_lora_worker.py", "."),
    (".env.example", "."),
    ("assets/app_icon.ico", "assets"),
    ("assets/app_icon.png", "assets"),
]
# httpx uses certifi for Telegram HTTPS. Keep the CA bundle explicit because
# recent certifi releases resolve cacert.pem through importlib.resources, which
# can otherwise pass import-only self-tests but fail when the frozen app first
# constructs its TLS context.
bundled_data += collect_data_files("certifi")
# The bundled Codex build runtime patches ssl.py to load this additional local
# distrust list. Normal CPython distributions do not have it, so include it
# only when the interpreter used for packaging actually provides it.
runtime_ssl_data = Path(ssl.__file__).with_name("codex-rejected-cas.pem")
if runtime_ssl_data.is_file():
    bundled_data.append((str(runtime_ssl_data), "."))

a = Analysis(
    ["launcher.py"],
    pathex=[],
    binaries=[],
    datas=bundled_data,
    hiddenimports=hidden_imports,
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
    name="UnknowCornbot",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    icon="assets/app_icon.ico",
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
