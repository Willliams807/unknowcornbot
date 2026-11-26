"""Loopback-only first-run configuration server for the packaged application."""

from __future__ import annotations

import hmac
import ipaddress
import json
import os
import re
import secrets
import tempfile
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from dotenv import dotenv_values
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.middleware.sessions import SessionMiddleware

from app_paths import RESOURCE_ROOT


SETUP_HTML_PATH = RESOURCE_ROOT / "setup.html"
BOT_TOKEN_PLACEHOLDER = "PASTE_YOUR_EXISTING_BOTFATHER_TOKEN_HERE"
ADMIN_IDS_PLACEHOLDER = "123456789"
BOT_TOKEN_PATTERN = re.compile(r"^[1-9][0-9]{4,19}:[A-Za-z0-9_-]{20,}$")
MANAGED_KEYS = (
    "BOT_TOKEN",
    "ADMIN_USER_IDS",
    "TARGET_CHAT_ID",
    "DASHBOARD_PASSWORD",
    "DASHBOARD_SESSION_SECRET",
)
MAX_REQUEST_BYTES = 16_384


class SetupValidationError(ValueError):
    """A safe, field-specific validation error for the setup form."""

    def __init__(self, field: str, code: str) -> None:
        super().__init__(code)
        self.field = field
        self.code = code


def _env_values(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    parsed = dotenv_values(path, encoding="utf-8-sig", interpolate=False)
    return {key: value or "" for key, value in parsed.items() if key}


def _token_configured(value: str) -> bool:
    return value != BOT_TOKEN_PLACEHOLDER and bool(BOT_TOKEN_PATTERN.fullmatch(value))


def _parse_admin_ids(value: str) -> list[int]:
    if not value.strip():
        raise SetupValidationError("admin_user_ids", "required")
    result: list[int] = []
    seen: set[int] = set()
    for item in value.split(","):
        candidate = item.strip()
        if not re.fullmatch(r"[0-9]+", candidate):
            raise SetupValidationError("admin_user_ids", "invalid")
        user_id = int(candidate)
        if user_id <= 0:
            raise SetupValidationError("admin_user_ids", "invalid")
        if user_id not in seen:
            seen.add(user_id)
            result.append(user_id)
    if not result:
        raise SetupValidationError("admin_user_ids", "required")
    return result


def _parse_optional_chat_id(value: str) -> int | None:
    candidate = value.strip()
    if not candidate:
        return None
    if not re.fullmatch(r"-?[0-9]+", candidate):
        raise SetupValidationError("target_chat_id", "invalid")
    return int(candidate)


def _safe_existing_ids(value: str) -> list[int]:
    if value.strip() == ADMIN_IDS_PLACEHOLDER:
        return []
    try:
        return _parse_admin_ids(value)
    except SetupValidationError:
        return []


def _safe_existing_chat_id(value: str) -> tuple[int | None, bool]:
    try:
        return _parse_optional_chat_id(value), True
    except SetupValidationError:
        return None, False


def setup_state(env_path: Path) -> dict[str, Any]:
    """Return setup status without exposing any secret value."""
    values = _env_values(env_path)
    admin_ids = _safe_existing_ids(values.get("ADMIN_USER_IDS", ""))
    target_chat_id, target_chat_id_valid = _safe_existing_chat_id(
        values.get("TARGET_CHAT_ID", "")
    )
    fields = {
        "bot_token_configured": _token_configured(values.get("BOT_TOKEN", "")),
        "admin_user_ids_configured": bool(admin_ids),
        "target_chat_id_valid": target_chat_id_valid,
        "dashboard_password_configured": bool(
            values.get("DASHBOARD_PASSWORD", "").strip()
        ),
        "session_secret_configured": bool(
            values.get("DASHBOARD_SESSION_SECRET", "").strip()
        ),
    }
    configured = bool(
        fields["bot_token_configured"]
        and fields["admin_user_ids_configured"]
        and fields["target_chat_id_valid"]
        and fields["dashboard_password_configured"]
        and fields["session_secret_configured"]
    )
    return {
        "configured": configured,
        "fields": fields,
        "admin_user_ids": admin_ids,
        "target_chat_id": target_chat_id,
    }


def _encode_env_value(value: str) -> str:
    # JSON string quoting is compatible with python-dotenv's double-quoted
    # syntax and safely preserves spaces, #, equals signs and backslashes.
    return json.dumps(value, ensure_ascii=False)


def _atomic_update_env(env_path: Path, updates: Mapping[str, str]) -> None:
    """Atomically update selected keys while retaining comments and unknown keys."""
    env_path.parent.mkdir(parents=True, exist_ok=True)
    original = (
        env_path.read_text(encoding="utf-8-sig").splitlines()
        if env_path.exists()
        else []
    )
    output: list[str] = []
    written: set[str] = set()
    for line in original:
        match = re.match(
            r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line
        )
        key = match.group(1) if match else None
        if key in updates:
            if key not in written:
                output.append(f"{key}={_encode_env_value(updates[key])}")
                written.add(key)
            # Drop duplicate managed assignments so the saved value is
            # unambiguous to every dotenv reader.
            continue
        output.append(line)
    for key in MANAGED_KEYS:
        if key in updates and key not in written:
            output.append(f"{key}={_encode_env_value(updates[key])}")
            written.add(key)

    payload = "\n".join(output).rstrip("\n") + "\n"
    handle, temporary_name = tempfile.mkstemp(
        prefix=f".{env_path.name}.", suffix=".tmp", dir=env_path.parent
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, env_path)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def ensure_session_secret(env_path: Path) -> None:
    values = _env_values(env_path)
    if values.get("DASHBOARD_SESSION_SECRET", "").strip():
        return
    _atomic_update_env(
        env_path, {"DASHBOARD_SESSION_SECRET": secrets.token_urlsafe(48)}
    )


def save_setup_configuration(env_path: Path, values: Mapping[str, str]) -> dict[str, Any]:
    """Validate and persist setup values for trusted local desktop callers."""
    env_path = env_path.resolve()
    updates = _validated_updates(dict(values), _env_values(env_path))
    _atomic_update_env(env_path, updates)
    return setup_state(env_path)


def _validated_updates(body: Any, existing: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(body, dict):
        raise SetupValidationError("request", "invalid")
    for field in (
        "bot_token",
        "admin_user_ids",
        "target_chat_id",
        "dashboard_password",
    ):
        if field not in body or not isinstance(body[field], str):
            raise SetupValidationError(field, "invalid")

    supplied_token = body["bot_token"].strip()
    token = supplied_token or existing.get("BOT_TOKEN", "")
    if supplied_token and not BOT_TOKEN_PATTERN.fullmatch(supplied_token):
        raise SetupValidationError("bot_token", "invalid")

    supplied_admin_ids = body["admin_user_ids"].strip()
    admin_ids = (
        _parse_admin_ids(supplied_admin_ids)
        if supplied_admin_ids
        else None
    )
    target_chat_id = _parse_optional_chat_id(body["target_chat_id"])

    supplied_password = body["dashboard_password"]
    password = supplied_password or existing.get("DASHBOARD_PASSWORD", "")
    if supplied_password and not supplied_password.strip():
        raise SetupValidationError("dashboard_password", "required")
    if "\x00" in supplied_password or "\r" in supplied_password or "\n" in supplied_password:
        raise SetupValidationError("dashboard_password", "invalid")

    session_secret = existing.get("DASHBOARD_SESSION_SECRET", "").strip()
    if not session_secret:
        session_secret = secrets.token_urlsafe(48)
    return {
        "BOT_TOKEN": token,
        "ADMIN_USER_IDS": (
            ",".join(str(user_id) for user_id in admin_ids)
            if admin_ids is not None
            else existing.get("ADMIN_USER_IDS", "")
        ),
        "TARGET_CHAT_ID": "" if target_chat_id is None else str(target_chat_id),
        "DASHBOARD_PASSWORD": password,
        "DASHBOARD_SESSION_SECRET": session_secret,
    }


def _is_loopback(request: Request) -> bool:
    if request.client is None:
        return False
    candidate = request.client.host.split("%", 1)[0]
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False


def _host_is_loopback(request: Request) -> bool:
    raw_host = request.headers.get("host", "")
    if not raw_host or any(character.isspace() for character in raw_host):
        return False
    try:
        parsed = urlsplit(f"//{raw_host}")
        hostname = parsed.hostname
        # Reading port also validates malformed values such as :not-a-port.
        _ = parsed.port
    except ValueError:
        return False
    if parsed.username or parsed.password or parsed.path or not hostname:
        return False
    if hostname.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _origin_is_loopback(request: Request) -> bool:
    origin = request.headers.get("origin")
    # Non-browser clients do not normally send Origin.  They still need the
    # signed session cookie and CSRF header, so an absent Origin is acceptable.
    if not origin:
        return True
    try:
        parsed = urlsplit(origin)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError:
        return False
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or not hostname
    ):
        return False
    if hostname.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _error(field: str, code: str, status_code: int = 422) -> JSONResponse:
    return JSONResponse(
        {"error": "invalid_configuration", "field": field, "code": code},
        status_code=status_code,
    )


def create_setup_app(env_path: Path, html_path: Path | None = None) -> FastAPI:
    """Create a setup app that rejects every non-loopback connection."""
    env_path = env_path.resolve()
    html_path = (html_path or SETUP_HTML_PATH).resolve()
    ensure_session_secret(env_path)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        SessionMiddleware,
        secret_key=secrets.token_urlsafe(48),
        same_site="strict",
        https_only=False,
    )
    # Both actual peer and Host/Origin are validated below.  Parsing Host
    # ourselves also handles bracketed IPv6 loopback with an optional port.
    app.state.env_path = env_path
    app.state.setup_html_path = html_path

    @app.middleware("http")
    async def local_only(request: Request, call_next: Any) -> Response:
        if not _is_loopback(request):
            return JSONResponse({"error": "loopback_only"}, status_code=403)
        if not _host_is_loopback(request):
            return JSONResponse({"error": "invalid_host"}, status_code=400)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.get("/")
    async def home() -> FileResponse:
        return FileResponse(html_path, media_type="text/html; charset=utf-8")

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "setup", "service": "unknowcornbot-setup"}

    @app.get("/api/setup/state")
    async def state(request: Request) -> JSONResponse:
        csrf_token = request.session.get("setup_csrf_token")
        if not isinstance(csrf_token, str) or not csrf_token:
            csrf_token = secrets.token_urlsafe(32)
            request.session["setup_csrf_token"] = csrf_token
        return JSONResponse({**setup_state(env_path), "csrf_token": csrf_token})

    @app.post("/api/setup/save")
    async def save(request: Request) -> JSONResponse:
        if not _origin_is_loopback(request):
            return JSONResponse({"error": "invalid_origin"}, status_code=403)
        expected = request.session.get("setup_csrf_token")
        supplied = request.headers.get("x-setup-token")
        if not (
            isinstance(expected, str)
            and expected
            and isinstance(supplied, str)
            and hmac.compare_digest(expected, supplied)
        ):
            return JSONResponse({"error": "invalid_csrf"}, status_code=403)
        try:
            content_length = int(request.headers.get("content-length", "0"))
        except ValueError:
            return _error("request", "invalid", 400)
        if content_length < 0 or content_length > MAX_REQUEST_BYTES:
            return JSONResponse({"error": "request_too_large"}, status_code=413)
        try:
            raw_body = await request.body()
            if len(raw_body) > MAX_REQUEST_BYTES:
                return JSONResponse({"error": "request_too_large"}, status_code=413)
            body = json.loads(raw_body)
        except (UnicodeDecodeError, ValueError):
            return _error("request", "invalid", 400)
        try:
            updates = _validated_updates(body, _env_values(env_path))
            _atomic_update_env(env_path, updates)
        except SetupValidationError as exc:
            return _error(exc.field, exc.code)
        except OSError:
            return JSONResponse({"error": "save_failed"}, status_code=500)

        # Rotate the browser session's CSRF value after a successful write.
        # SessionMiddleware cookies are stateless, so this is defense in depth
        # for the active browser rather than a server-side replay registry.
        request.session["setup_csrf_token"] = secrets.token_urlsafe(32)
        return JSONResponse(
            {
                "ok": True,
                "configured": setup_state(env_path)["configured"],
                "restart_required": True,
            }
        )

    return app

