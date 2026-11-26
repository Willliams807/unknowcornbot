"""Windows one-click launcher used by the PyInstaller executable."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Mapping

from app_paths import application_root, resource_root


PRODUCT_NAME = "UnknowCornbot"
DEFAULT_PORT = 8000
OLLAMA_TAGS_URL = "http://127.0.0.1:11434/api/tags"
MUTEX_NAME = r"Local\UnknowCornbot.SingleInstance"
DESKTOP_WINDOW_TITLE = "UnknowCornbot Control Center"
ERROR_ALREADY_EXISTS = 183
ENV_TEMPLATE = """BOT_TOKEN=PASTE_YOUR_EXISTING_BOTFATHER_TOKEN_HERE
ADMIN_USER_IDS=123456789
TARGET_CHAT_ID=
DATABASE_PATH=data/bot.sqlite3
TARGETS_FILE=data/targets.json
DASHBOARD_PASSWORD=
DASHBOARD_SESSION_SECRET=
DASHBOARD_COOKIE_SECURE=false
HOST=127.0.0.1
PORT=8000
LOG_LEVEL=INFO
TRAINING_PYTHON=
TRAINING_ALLOW_CPU=false
TRAINING_QUANTIZATION=none
"""

LOGGER = logging.getLogger("unknowcornbot.launcher")
_MUTEX_HANDLE: int | None = None


def configure_logging(root: Path) -> Path:
    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    log_path = data_dir / "launcher.log"
    handler = RotatingFileHandler(
        log_path,
        maxBytes=2_000_000,
        backupCount=2,
        encoding="utf-8",
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    if not any(
        isinstance(existing, RotatingFileHandler)
        and Path(existing.baseFilename) == log_path.resolve()
        for existing in root_logger.handlers
    ):
        root_logger.addHandler(handler)
    if not any(
        isinstance(existing, logging.StreamHandler)
        and not isinstance(existing, RotatingFileHandler)
        for existing in root_logger.handlers
    ):
        console = logging.StreamHandler()
        console.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        root_logger.addHandler(console)
    return log_path


def show_message(title: str, message: str, *, warning: bool = False) -> None:
    """Show a native Windows message, falling back to the console."""
    LOGGER.warning("%s: %s", title, message) if warning else LOGGER.info(
        "%s: %s", title, message
    )
    if os.name == "nt":
        flags = 0x30 if warning else 0x40  # warning or information icon
        try:
            ctypes.windll.user32.MessageBoxW(None, message, title, flags)
            return
        except (AttributeError, OSError):
            pass
    print(f"{title}: {message}")


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if (
            len(value) >= 2
            and value[0] == value[-1]
            and value[0] in {'"', "'"}
        ):
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def _write_env_example(root: Path, resources: Path) -> Path:
    target = root / ".env.example"
    bundled = resources / ".env.example"
    if not target.exists():
        if bundled.exists() and bundled.resolve() != target.resolve():
            shutil.copyfile(bundled, target)
        else:
            target.write_text(ENV_TEMPLATE, encoding="utf-8")
    return target


def open_text_file(path: Path) -> None:
    try:
        if os.name == "nt":
            subprocess.Popen(["notepad.exe", str(path)])
        else:
            webbrowser.open(path.as_uri())
    except OSError:
        LOGGER.exception("Unable to open %s", path)


def ensure_session_secret(env_path: Path) -> None:
    """Generate a local session-signing secret without printing or logging it."""
    values = parse_env_file(env_path)
    if values.get("DASHBOARD_SESSION_SECRET", "").strip():
        return
    lines = env_path.read_text(encoding="utf-8-sig").splitlines()
    replacement = f"DASHBOARD_SESSION_SECRET={secrets.token_urlsafe(48)}"
    for index, line in enumerate(lines):
        if line.strip().startswith("DASHBOARD_SESSION_SECRET="):
            lines[index] = replacement
            break
    else:
        lines.append(replacement)
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def ensure_configuration(root: Path, resources: Path) -> bool:
    """Create the local config and report whether full bot startup is ready.

    An incomplete configuration is not a launcher error.  The caller starts a
    loopback-only setup panel instead of Telegram polling, so a freshly
    extracted portable build opens immediately without modal warning loops.
    """
    example = _write_env_example(root, resources)
    env_path = root / ".env"
    if not env_path.exists():
        shutil.copyfile(example, env_path)
    ensure_session_secret(env_path)
    from setup_server import setup_state

    return bool(setup_state(env_path)["configured"])


def dashboard_port(values: Mapping[str, str]) -> int:
    try:
        port = int(values.get("PORT", str(DEFAULT_PORT)))
    except (TypeError, ValueError):
        return DEFAULT_PORT
    return port if 1 <= port <= 65535 else DEFAULT_PORT


def dashboard_url(values: Mapping[str, str]) -> str:
    return f"http://127.0.0.1:{dashboard_port(values)}/"


def json_health(url: str, timeout: float = 1.5) -> dict[str, object] | None:
    try:
        request = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return payload if isinstance(payload, dict) else None
    except (OSError, UnicodeError, ValueError, urllib.error.URLError):
        return None


def dashboard_is_running(url: str) -> bool:
    payload = json_health(url.rstrip("/") + "/healthz")
    return bool(
        payload
        and payload.get("status") in {"ok", "setup"}
        and payload.get("service") in {"unknowcornbot", "unknowcornbot-setup"}
    )


def ollama_is_running() -> bool:
    payload = json_health(OLLAMA_TAGS_URL)
    return bool(payload is not None and isinstance(payload.get("models", []), list))


def ollama_candidates(environment: Mapping[str, str] | None = None) -> list[Path]:
    environment = os.environ if environment is None else environment
    candidates: list[Path] = []
    found = shutil.which("ollama")
    if found:
        candidates.append(Path(found))
    for base, relative in (
        (environment.get("LOCALAPPDATA"), Path("Programs") / "Ollama" / "ollama.exe"),
        (environment.get("LOCALAPPDATA"), Path("Ollama") / "ollama.exe"),
        (environment.get("PROGRAMFILES"), Path("Ollama") / "ollama.exe"),
    ):
        if base:
            candidates.append(Path(base) / relative)
    unique: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        normalized = str(candidate).casefold()
        if normalized not in seen:
            seen.add(normalized)
            unique.append(candidate)
    return unique


def find_ollama(environment: Mapping[str, str] | None = None) -> Path | None:
    return next((path for path in ollama_candidates(environment) if path.is_file()), None)


def start_ollama(root: Path, wait_seconds: float = 15.0) -> bool:
    if ollama_is_running():
        LOGGER.info("Ollama is already running")
        return True
    executable = find_ollama()
    if executable is None:
        LOGGER.warning("Ollama executable was not found")
        return False
    log_path = root / "data" / "ollama.log"
    try:
        log_stream = log_path.open("a", encoding="utf-8")
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            subprocess.Popen(
                [str(executable), "serve"],
                cwd=str(root),
                stdin=subprocess.DEVNULL,
                stdout=log_stream,
                stderr=subprocess.STDOUT,
                creationflags=creation_flags,
            )
        finally:
            log_stream.close()
    except OSError:
        LOGGER.exception("Unable to start Ollama")
        return False
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if ollama_is_running():
            LOGGER.info("Ollama started successfully")
            return True
        time.sleep(0.5)
    LOGGER.warning("Ollama did not become ready within %.1f seconds", wait_seconds)
    return False


def acquire_single_instance() -> bool:
    """Acquire a Windows named mutex for the lifetime of this process."""
    global _MUTEX_HANDLE
    if os.name != "nt":
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        LOGGER.warning("Unable to create the single-instance mutex")
        return True
    _MUTEX_HANDLE = int(handle)
    return ctypes.get_last_error() != ERROR_ALREADY_EXISTS


def activate_existing_desktop_window() -> bool:
    """Bring the existing native control center to the foreground."""
    if os.name != "nt":
        return False
    user32 = ctypes.windll.user32
    for title in (
        "UnknowCornbot 控制中心",
        DESKTOP_WINDOW_TITLE,
        "Центр управления UnknowCornbot",
        "مرکز کنترل UnknowCornbot",
    ):
        handle = user32.FindWindowW(None, title)
        if handle:
            user32.ShowWindow(handle, 9)  # SW_RESTORE
            user32.SetForegroundWindow(handle)
            return True
    return False


def open_dashboard_when_ready(url: str, timeout_seconds: float = 90.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if dashboard_is_running(url):
            LOGGER.info("Dashboard is ready at %s", url)
            webbrowser.open(url)
            return
        time.sleep(1.0)
    LOGGER.error("Dashboard did not become ready within %.1f seconds", timeout_seconds)


def run_setup_panel(root: Path, values: Mapping[str, str]) -> int:
    """Run the local setup UI without starting Ollama or Telegram polling."""
    import uvicorn

    from setup_server import create_setup_app

    panel_url = dashboard_url(values)
    LOGGER.warning(
        "Configuration is incomplete; starting the loopback-only setup panel at %s",
        panel_url,
    )
    threading.Thread(
        target=open_dashboard_when_ready,
        args=(panel_url,),
        name="setup-panel-opener",
        daemon=True,
    ).start()
    print(f"{PRODUCT_NAME} setup is starting at {panel_url}")
    print("Telegram polling is OFF until the required configuration is saved.")
    print("After saving, close this window and double-click the EXE again.")
    try:
        uvicorn.run(
            create_setup_app(root / ".env"),
            host="127.0.0.1",
            port=dashboard_port(values),
            workers=1,
            proxy_headers=False,
        )
        return 0
    except KeyboardInterrupt:
        LOGGER.info("Setup panel stopped by user")
        return 0


def packaged_self_test() -> int:
    """Verify bundled imports and resources without starting Telegram or Ollama."""
    phase = "resource_check"
    resources = resource_root()
    required = [
        resources / "dashboard.html",
        resources / "setup.html",
        resources / ".env.example",
        resources / "assets" / "app_icon.ico",
        resources / "assets" / "app_icon.png",
    ]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        print("self-test failed: missing bundled resources: " + ", ".join(missing))
        return 1
    try:
        phase = "dependency_imports"
        import ssl

        import certifi

        from dashboard import create_dashboard_app
        from desktop_app import LANGUAGES, T
        from setup_server import create_setup_app
        from storage import SQLiteStore

        phase = "application_construction"
        with tempfile.TemporaryDirectory(prefix="unknowcornbot-self-test-") as temp:
            root = Path(temp)
            store = SQLiteStore(root / "bot.sqlite3", root / "targets.json", None)
            create_dashboard_app(store, "", "", False)
            create_setup_app(root / ".env", resources / "setup.html")
        if set(LANGUAGES) != set(T) or any(set(table) != set(T["en"]) for table in T.values()):
            raise RuntimeError("desktop translations are incomplete")
        phase = "certifi_resolution"
        ca_bundle = Path(certifi.where())
        if not ca_bundle.is_file():
            raise FileNotFoundError(f"certifi CA bundle is missing: {ca_bundle}")
        phase = "tls_context"
        ssl.create_default_context(cafile=str(ca_bundle))
    except Exception as exc:
        print(f"self-test failed during {phase}: {type(exc).__name__}: {exc}")
        if "--self-test-verbose" in sys.argv[1:]:
            import traceback

            traceback.print_exc()
        return 1
    print("UnknowCornbot packaged self-test: OK")
    return 0


def run() -> int:
    if "--self-test" in sys.argv[1:]:
        return packaged_self_test()
    root = application_root()
    resources = resource_root()
    os.chdir(root)
    log_path = configure_logging(root)
    LOGGER.info("Starting %s one-click launcher", PRODUCT_NAME)

    if not acquire_single_instance():
        LOGGER.info("Another launcher instance is already active")
        if not activate_existing_desktop_window():
            show_message(PRODUCT_NAME, "UnknowCornbot is already running.")
        return 0

    # Ensure the local files exist, but let the native setup screen collect
    # missing values instead of opening a browser.
    ensure_configuration(root, resources)
    try:
        from desktop_app import run_desktop

        return run_desktop(root, log_path, start_ollama=start_ollama)
    except KeyboardInterrupt:
        LOGGER.info("Stopped by user")
        return 0
    except SystemExit as exc:
        if exc.code in (None, 0):
            return 0
        message = str(exc.code)
        LOGGER.error("Bot startup stopped: %s", message)
        show_message(
            f"{PRODUCT_NAME} - startup failed",
            f"{message}\n\nDetails: {log_path}",
            warning=True,
        )
        return 1
    except Exception as exc:  # Last-resort guard for a windowed/packaged launch.
        LOGGER.exception("Unhandled launcher error")
        show_message(
            f"{PRODUCT_NAME} - unexpected error",
            f"{type(exc).__name__}: {exc}\n\nDetails: {log_path}",
            warning=True,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(run())
