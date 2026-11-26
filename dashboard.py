"""Authenticated FastAPI dashboard for the bot's runtime configuration."""

from __future__ import annotations

import asyncio

import hmac
import io
import json
import secrets
import time
import zipfile
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.middleware.sessions import SessionMiddleware
from telegram import Update

from app_paths import RESOURCE_ROOT
from status_codes import CODEBOOK
from storage import SQLiteStore
from extensions import LocalOllamaProvider, ReplyContext, finalize_llm_replies
from reliable_delivery import ReliableDeliveryWorker
from trainer import TrainingExecutor

HTML_PATH = RESOURCE_ROOT / "dashboard.html"

COMMAND_GUIDE = [
    {
        "command": "/addclown",
        "usage": "回复目标用户的一条消息后发送",
        "description": "将被回复消息的发送者加入目标名单；仅管理员可用，最多 5 人。",
        "result": "201 成功，200 已存在，400 未回复消息，404 无法识别发送者，409 已达上限，422 目标是机器人",
    },
    {
        "command": "/removeclown",
        "usage": "回复目标用户的一条消息后发送",
        "description": "按数字用户 ID 从目标名单移除；仅管理员可用。",
        "result": "202 成功，400 未回复消息，404 不存在或无法识别发送者",
    },
    {
        "command": "/listclowns",
        "usage": "直接发送",
        "description": "检查目标名单是否为空；完整姓名和 ID 在本面板的“目标人物”区域查看。",
        "result": "105 名单非空，106 名单为空",
    },
    {
        "command": "/clownhelp",
        "usage": "直接发送",
        "description": "返回帮助码；完整操作说明在本面板查看。",
        "result": "107",
    },
    {
        "command": "/myid",
        "usage": "直接发送",
        "description": "返回执行者自己的 Telegram 数字用户 ID。",
        "result": "直接返回数字 ID",
    },
    {
        "command": "/chatid",
        "usage": "直接发送",
        "description": "返回当前群聊的 Telegram 数字 ID。",
        "result": "直接返回数字 ID",
    },
    {
        "command": "/addllm",
        "usage": "回复用户消息后发送",
        "description": "将被回复消息的发送者加入独立的 LLM 指定用户名单；仅管理员可用。添加后需在面板选择“仅指定用户”或组合触发模式。",
        "result": "203 成功，204 已存在，400 未回复，404 无法识别，409 LLM 名单已达 50 人，422 目标是机器人",
    },
    {
        "command": "/removellm",
        "usage": "回复用户消息后发送",
        "description": "从 LLM 指定用户名单移除；仅管理员可用。",
        "result": "205 成功，400 未回复，404 不存在或无法识别",
    },
    {
        "command": "/listllm",
        "usage": "直接发送",
        "description": "检查 LLM 指定用户名单是否为空；详情在本面板查看。",
        "result": "108 名单非空，109 名单为空",
    },
]


def create_dashboard_app(
    store: SQLiteStore,
    password: str,
    session_secret: str,
    cookie_secure: bool,
    telegram_application: Any | None = None,
    training_executor: TrainingExecutor | None = None,
) -> FastAPI:
    executor = training_executor or TrainingExecutor(store.path.parent)

    def training_jobs_with_runtime() -> list[dict[str, Any]]:
        jobs = store.training_jobs()
        for job in jobs:
            runtime = executor.status(int(job["id"]))
            job["status"] = str(runtime.get("status", job["status"]))
            job["runtime"] = runtime
        return jobs

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if telegram_application is not None:
            await telegram_application.initialize()
            try:
                if telegram_application.updater is None:
                    raise RuntimeError("python-telegram-bot updater is unavailable")
                await telegram_application.updater.start_polling(allowed_updates=Update.ALL_TYPES)
                delivery_worker = ReliableDeliveryWorker(store, telegram_application.bot)
                telegram_application.bot_data["delivery_worker"] = delivery_worker
                telegram_application.bot_data["delivery_task"] = asyncio.create_task(
                    delivery_worker.run(), name="telegram-reliable-delivery"
                )
                await telegram_application.start()
                yield
            finally:
                delivery_task = telegram_application.bot_data.pop("delivery_task", None)
                telegram_application.bot_data.pop("delivery_worker", None)
                if delivery_task is not None:
                    delivery_task.cancel()
                    try:
                        await delivery_task
                    except asyncio.CancelledError:
                        pass
                if telegram_application.updater.running:
                    await telegram_application.updater.stop()
                if telegram_application.running:
                    await telegram_application.stop()
                await telegram_application.shutdown()
        else:
            yield

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.add_middleware(
        SessionMiddleware,
        secret_key=session_secret or secrets.token_urlsafe(48),
        same_site="strict",
        https_only=cookie_secure,
    )
    app.state.store = store
    app.state.dashboard_password = password
    app.state.login_attempts = defaultdict(deque)
    app.state.training_executor = executor

    @app.get("/")
    async def home() -> FileResponse:
        return FileResponse(HTML_PATH, media_type="text/html; charset=utf-8")

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "unknowcornbot"}

    def authenticated(request: Request) -> bool:
        return bool(request.session.get("dashboard_authenticated"))

    def unauthorized() -> JSONResponse:
        return JSONResponse({"error": "unauthorized"}, status_code=401)

    def csrf_valid(request: Request) -> bool:
        expected = request.session.get("csrf_token")
        supplied = request.headers.get("x-csrf-token")
        return bool(expected and supplied and hmac.compare_digest(expected, supplied))

    @app.post("/api/login")
    async def login(request: Request) -> JSONResponse:
        if not password:
            return JSONResponse({"error": "dashboard_not_configured"}, status_code=503)
        source_ip = request.client.host if request.client else "unknown"
        attempts = app.state.login_attempts[source_ip]
        now = time.monotonic()
        while attempts and now - attempts[0] > 60:
            attempts.popleft()
        if len(attempts) >= 8:
            return JSONResponse({"error": "rate_limited"}, status_code=429)
        attempts.append(now)
        try:
            body: Any = await request.json()
        except ValueError:
            body = {}
        provided = body.get("password", "") if isinstance(body, dict) else ""
        if not isinstance(provided, str) or not hmac.compare_digest(password, provided):
            return JSONResponse({"error": "invalid_credentials"}, status_code=401)
        request.session.clear()
        csrf_token = secrets.token_urlsafe(32)
        request.session["dashboard_authenticated"] = True
        request.session["csrf_token"] = csrf_token
        return JSONResponse({"csrf_token": csrf_token})

    @app.post("/api/logout")
    async def logout(request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        if not csrf_valid(request):
            return JSONResponse({"error": "invalid_csrf"}, status_code=403)
        request.session.clear()
        return JSONResponse({"ok": True})

    @app.get("/api/state")
    async def state(request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        llm_settings = store.llm_settings()
        prompt_provider = LocalOllamaProvider(
            str(llm_settings["endpoint"]),
            str(llm_settings["model"]),
            str(llm_settings["system_prompt"]),
            int(llm_settings["max_chars"]),
        )
        return JSONResponse(
            {
                "csrf_token": request.session.get("csrf_token"),
                "settings": store.runtime_settings(),
                "chats": store.chats(),
                "targets": [
                    {"user_id": user_id, "display_name": name}
                    for user_id, name in store.targets().items()
                ],
                "llm_targets": [
                    {"user_id": user_id, "display_name": name}
                    for user_id, name in store.llm_targets().items()
                ],
                "codes": CODEBOOK,
                "commands": COMMAND_GUIDE,
                "llm": {**llm_settings, "prompt_receipt": prompt_provider.prompt_receipt()},
                "llm_runtime": store.llm_generation_status(),
                "outbox_summary": store.outbox_summary(),
                "training_samples": store.training_samples(),
                "training_jobs": training_jobs_with_runtime(),
                "database": store.database_snapshot(),
                "training_runtime": {
                    **executor.preflight(),
                    "sample_count": len(store.training_samples()),
                    "selected_sample_count": len(store.training_samples(selected_only=True)),
                    "recommended_minimum": 100,
                    "executor_available": True,
                },
            }
        )

    @app.get("/api/llm/runtime")
    async def llm_runtime(request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        return JSONResponse(store.llm_generation_status())

    @app.post("/api/outbox/retry-failed")
    async def retry_failed_outbox(request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        if not csrf_valid(request):
            return JSONResponse({"error": "invalid_csrf"}, status_code=403)
        count = store.retry_failed_outbox()
        if telegram_application is not None:
            worker = telegram_application.bot_data.get("delivery_worker")
            if worker is not None:
                worker.wake()
        return JSONResponse({"ok": True, "retried": count})

    @app.post("/api/settings")
    async def update_settings(request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        if not csrf_valid(request):
            return JSONResponse({"error": "invalid_csrf"}, status_code=403)
        try:
            body = await request.json()
            active_value = body.get("active_chat_id")
            active_chat_id = int(active_value) if active_value not in (None, "") else None
            enabled = body["auto_reply_enabled"]
            cooldown_seconds = int(body["cooldown_seconds"])
            if not isinstance(enabled, bool):
                raise ValueError
            if not 1 <= cooldown_seconds <= 86400:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "invalid_settings"}, status_code=422)
        if active_chat_id is not None and not store.is_known_active_chat(active_chat_id):
            return JSONResponse({"error": "chat_not_active_or_unknown"}, status_code=422)
        store.update_runtime_settings(active_chat_id, enabled, cooldown_seconds)
        return JSONResponse({"ok": True})

    @app.post("/api/targets/{user_id}/remove")
    async def remove_target(user_id: int, request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        if not csrf_valid(request):
            return JSONResponse({"error": "invalid_csrf"}, status_code=403)
        removed = store.remove_target_by_id(user_id)
        if not removed:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return JSONResponse({"ok": True})

    @app.post("/api/llm-targets/{user_id}/remove")
    async def remove_llm_target(user_id: int, request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        if not csrf_valid(request):
            return JSONResponse({"error": "invalid_csrf"}, status_code=403)
        removed = store.remove_llm_target(user_id)
        if not removed:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return JSONResponse({"ok": True})

    @app.post("/api/llm/settings")
    async def update_llm_settings(request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        if not csrf_valid(request):
            return JSONResponse({"error": "invalid_csrf"}, status_code=403)
        try:
            body = await request.json()
            enabled = body["enabled"]
            if not isinstance(enabled, bool):
                raise ValueError
            store.update_llm_settings(
                enabled=enabled,
                endpoint=str(body["endpoint"]),
                model=str(body["model"]),
                system_prompt=str(body["system_prompt"]),
                cooldown_seconds=int(body["cooldown_seconds"]),
                max_chars=int(body["max_chars"]),
                trigger_mode=str(body["trigger_mode"]),
                style_filter_enabled=body.get(
                    "style_filter_enabled",
                    store.llm_settings()["style_filter_enabled"],
                ),
            )
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "invalid_llm_settings"}, status_code=422)
        return JSONResponse({"ok": True})

    @app.post("/api/llm/prompt-test")
    async def prompt_test(request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        if not csrf_valid(request):
            return JSONResponse({"error": "invalid_csrf"}, status_code=403)
        try:
            body = await request.json()
            test_message = str(body["message"]).strip()
            if not test_message or len(test_message) > 4000:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "invalid_test_message"}, status_code=422)
        settings = store.llm_settings()
        provider = LocalOllamaProvider(
            str(settings["endpoint"]),
            str(settings["model"]),
            str(settings["system_prompt"]),
            int(settings["max_chars"]),
            examples=store.training_samples(selected_only=True)[:2],
        )
        context = ReplyContext(
            chat_id=0,
            user_id=0,
            display_name="dashboard-test",
            text=test_message,
            message_type="text",
        )
        try:
            raw_reply = await provider.create_reply(context)
        except Exception as exc:
            return JSONResponse(
                {
                    "error": "llm_generation_failed",
                    "error_type": type(exc).__name__,
                    "prompt_receipt": provider.prompt_receipt(),
                },
                status_code=502,
            )
        if not raw_reply:
            return JSONResponse(
                {"error": "empty_llm_reply", "prompt_receipt": provider.prompt_receipt()},
                status_code=502,
            )
        final_replies = finalize_llm_replies(
            raw_reply, bool(settings["style_filter_enabled"])
        )
        return JSONResponse(
            {
                "ok": True,
                "model": settings["model"],
                "prompt_receipt": provider.prompt_receipt(),
                "raw_reply": raw_reply,
                "final_replies": final_replies,
                "style_filter_enabled": settings["style_filter_enabled"],
                "example_count": min(2, len(store.training_samples(selected_only=True))),
            }
        )

    @app.post("/api/llm/test")
    async def test_llm(request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        if not csrf_valid(request):
            return JSONResponse({"error": "invalid_csrf"}, status_code=403)
        settings = store.llm_settings()
        provider = LocalOllamaProvider(
            str(settings["endpoint"]),
            str(settings["model"]),
            str(settings["system_prompt"]),
            int(settings["max_chars"]),
        )
        return JSONResponse({"ok": await provider.health()})

    @app.post("/api/training-samples")
    async def add_training_sample(request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        if not csrf_valid(request):
            return JSONResponse({"error": "invalid_csrf"}, status_code=403)
        try:
            body = await request.json()
            sample_id = store.add_training_sample(body["user_text"], body["assistant_text"])
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "invalid_training_sample"}, status_code=422)
        return JSONResponse({"ok": True, "id": sample_id})

    @app.put("/api/training-samples/{sample_id}")
    async def update_training_sample(sample_id: int, request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        if not csrf_valid(request):
            return JSONResponse({"error": "invalid_csrf"}, status_code=403)
        try:
            body = await request.json()
            updated = store.update_training_sample(
                sample_id, body["user_text"], body["assistant_text"]
            )
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "invalid_training_sample"}, status_code=422)
        if not updated:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return JSONResponse({"ok": True})

    @app.delete("/api/training-samples/{sample_id}")
    async def delete_training_sample(sample_id: int, request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        if not csrf_valid(request):
            return JSONResponse({"error": "invalid_csrf"}, status_code=403)
        if not store.remove_training_sample(sample_id):
            return JSONResponse({"error": "not_found"}, status_code=404)
        return JSONResponse({"ok": True})

    @app.post("/api/training-samples/selection")
    async def update_training_selection(request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        if not csrf_valid(request):
            return JSONResponse({"error": "invalid_csrf"}, status_code=403)
        try:
            body = await request.json()
            sample_ids = body["sample_ids"]
            if not isinstance(sample_ids, list) or any(
                isinstance(sample_id, bool) or not isinstance(sample_id, int)
                for sample_id in sample_ids
            ):
                raise ValueError
            selected_count = store.set_training_selection(sample_ids)
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "invalid_sample_selection"}, status_code=422)
        return JSONResponse({"ok": True, "selected_count": selected_count})

    @app.post("/api/training-samples/import")
    async def import_training_samples(request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        if not csrf_valid(request):
            return JSONResponse({"error": "invalid_csrf"}, status_code=403)
        try:
            body = await request.json()
            lines = [line for line in str(body["jsonl"]).splitlines() if line.strip()]
            parsed: list[dict[str, str]] = []
            for line in lines:
                item = json.loads(line)
                if "messages" in item:
                    messages = item["messages"]
                    user = next(message["content"] for message in messages if message["role"] == "user")
                    assistant = next(
                        message["content"] for message in messages if message["role"] == "assistant"
                    )
                    parsed.append({"user_text": user, "assistant_text": assistant})
                else:
                    parsed.append(
                        {"user_text": item["user_text"], "assistant_text": item["assistant_text"]}
                    )
            count = store.import_training_samples(parsed)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError, StopIteration):
            return JSONResponse({"error": "invalid_jsonl"}, status_code=422)
        return JSONResponse({"ok": True, "imported": count})

    @app.get("/api/training-samples/export")
    async def export_training_samples(request: Request) -> Response:
        if not authenticated(request):
            return unauthorized()
        system_prompt = str(store.llm_settings()["system_prompt"])
        selected_only = request.query_params.get("selected", "false").lower() == "true"
        samples = store.training_samples(selected_only=selected_only)
        if selected_only and not samples:
            return JSONResponse({"error": "no_selected_samples"}, status_code=422)
        lines = []
        for sample in reversed(samples):
            lines.append(
                json.dumps(
                    {
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": sample["user_text"]},
                            {"role": "assistant", "content": sample["assistant_text"]},
                        ]
                    },
                    ensure_ascii=False,
                )
            )
        return PlainTextResponse(
            "\n".join(lines) + ("\n" if lines else ""),
            headers={
                "Content-Disposition": (
                    'attachment; filename="selected-training-samples.jsonl"'
                    if selected_only
                    else 'attachment; filename="training-samples.jsonl"'
                )
            },
        )

    @app.post("/api/training-jobs")
    async def create_training_job(request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        if not csrf_valid(request):
            return JSONResponse({"error": "invalid_csrf"}, status_code=403)
        try:
            body = await request.json()
            job_id = store.create_training_job(
                name=str(body["name"]),
                base_model=str(body["base_model"]),
                output_model=str(body["output_model"]),
                config=body["config"],
            )
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "invalid_training_job"}, status_code=422)
        return JSONResponse({"ok": True, "id": job_id, "status": "prepared"})

    @app.get("/api/training/runtime")
    async def training_runtime(request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        return JSONResponse(executor.preflight(force=True))

    @app.get("/api/training-jobs/{job_id}/status")
    async def training_job_status(job_id: int, request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        if store.training_job_bundle_data(job_id) is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        try:
            runtime = executor.status(job_id)
            runtime["log_tail"] = executor.log_tail(job_id)
        except ValueError:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return JSONResponse(runtime)

    @app.post("/api/training-jobs/{job_id}/start")
    async def start_training_job(job_id: int, request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        if not csrf_valid(request):
            return JSONResponse({"error": "invalid_csrf"}, status_code=403)
        job = store.training_job_bundle_data(job_id)
        if job is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        try:
            runtime = executor.start(job)
        except ValueError:
            return JSONResponse({"error": "not_found"}, status_code=404)
        except RuntimeError as exc:
            if str(exc) == "training_job_already_running":
                return JSONResponse({"error": str(exc)}, status_code=409)
            return JSONResponse({"error": "training_start_failed"}, status_code=500)
        return JSONResponse({"ok": runtime.get("status") != "blocked", **runtime})

    @app.delete("/api/training-jobs/{job_id}")
    async def delete_training_job(job_id: int, request: Request) -> JSONResponse:
        if not authenticated(request):
            return unauthorized()
        if not csrf_valid(request):
            return JSONResponse({"error": "invalid_csrf"}, status_code=403)
        try:
            runtime = executor.status(job_id)
        except ValueError:
            return JSONResponse({"error": "not_found"}, status_code=404)
        if runtime.get("status") in {"queued", "running"}:
            return JSONResponse({"error": "training_job_running"}, status_code=409)
        if not store.remove_training_job(job_id):
            return JSONResponse({"error": "not_found"}, status_code=404)
        return JSONResponse({"ok": True})

    @app.get("/api/training-jobs/{job_id}/bundle")
    async def download_training_job(job_id: int, request: Request) -> Response:
        if not authenticated(request):
            return unauthorized()
        job = store.training_job_bundle_data(job_id)
        if job is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        dataset_lines = [
            json.dumps(
                {
                    "messages": [
                        {"role": "system", "content": job["system_prompt"]},
                        {"role": "user", "content": sample["user_text"]},
                        {"role": "assistant", "content": sample["assistant_text"]},
                    ]
                },
                ensure_ascii=False,
            )
            for sample in job["samples"]
        ]
        manifest = {
            key: value
            for key, value in job.items()
            if key not in {"system_prompt", "samples"}
        }
        manifest["source_sample_ids"] = [
            sample["source_sample_id"] for sample in job["samples"]
        ]
        readme = (
            "This bundle is a frozen training-task snapshot.\n"
            "dataset.jsonl contains the selected examples and the exact prompt snapshot.\n"
            "prompt.txt contains the same prompt; manifest.json contains LoRA parameters.\n"
            "Status 'prepared' means data is ready, not that fine-tuning has run.\n"
        )
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("dataset.jsonl", "\n".join(dataset_lines) + "\n")
            archive.writestr(
                "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2)
            )
            archive.writestr("prompt.txt", job["system_prompt"])
            archive.writestr("README.txt", readme)
        return Response(
            content=buffer.getvalue(),
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="training-job-{job_id}.zip"'
            },
        )

    return app
