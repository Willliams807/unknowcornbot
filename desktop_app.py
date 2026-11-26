"""Native multilingual desktop control center for UnknowCornbot."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, Callable

from telegram import Update

from app_paths import RESOURCE_ROOT
from bot import build_telegram_application, load_settings
from extensions import LocalOllamaProvider
from reliable_delivery import ReliableDeliveryWorker
from setup_server import SetupValidationError, save_setup_configuration, setup_state
from storage import SQLiteStore
from trainer import TrainingExecutor


LOGGER = logging.getLogger("unknowcornbot.desktop")

COLORS = {
    "window": "#0b1020",
    "sidebar": "#11182b",
    "panel": "#161f35",
    "panel_alt": "#1c2742",
    "border": "#2a3858",
    "text": "#f4f7ff",
    "muted": "#9cabc5",
    "accent": "#3bd6c6",
    "accent_dark": "#1c8f89",
    "success": "#45d483",
    "warning": "#ffbe55",
    "danger": "#ff6b7a",
}

LANGUAGES = {
    "zh": "中文",
    "en": "English",
    "ru": "Русский",
    "fa": "فارسی",
}

T: dict[str, dict[str, str]] = {
    "zh": {
        "app_title": "UnknowCornbot 控制中心",
        "subtitle": "Telegram 自动化与本地 AI 管理",
        "overview": "总览",
        "bot": "机器人设置",
        "targets": "目标名单",
        "llm": "本地 AI",
        "delivery": "可靠发送",
        "logs": "运行日志",
        "about": "关于",
        "language": "界面语言",
        "service": "机器人服务",
        "telegram": "Telegram",
        "ollama": "Ollama",
        "active_group": "当前群组",
        "online": "运行中",
        "offline": "未运行",
        "starting": "正在启动",
        "stopping": "正在停止",
        "available": "可用",
        "unavailable": "不可用",
        "not_selected": "未选择",
        "refresh": "刷新",
        "start": "启动服务",
        "stop": "停止服务",
        "status_hint": "状态会自动刷新，无需查看终端。",
        "quick_status": "实时状态",
        "llm_status": "AI 生成状态",
        "outbox_waiting": "待发送",
        "outbox_failed": "永久失败",
        "outbox_sent": "已发送",
        "settings_title": "群聊自动回复",
        "select_group": "启用群组",
        "auto_reply": "启用 🤡 自动回复",
        "cooldown": "群共享冷却（秒）",
        "save": "保存设置",
        "saved": "已保存",
        "invalid": "输入无效",
        "clown_targets": "🤡 目标",
        "llm_targets": "AI 指定用户",
        "name": "名称",
        "user_id": "用户 ID",
        "remove": "移除",
        "empty": "名单为空",
        "target_help": "添加目标仍需在 Telegram 群中回复用户消息后发送对应命令。",
        "llm_enabled": "启用本地 AI 回复",
        "endpoint": "本地服务地址",
        "model": "模型名称",
        "trigger": "触发方式",
        "cooldown_llm": "AI 冷却（秒）",
        "max_chars": "最大回复字符",
        "system_prompt": "系统提示词",
        "test_connection": "测试连接",
        "connection_ok": "模型连接正常",
        "connection_failed": "模型不可用或未安装",
        "mention": "提及或回复机器人",
        "targets_only": "仅指定用户",
        "mention_targets": "提及、回复或指定用户",
        "all_messages": "所有普通消息",
        "delivery_title": "SQLite 持久化发件箱",
        "delivery_note": "先写入数据库再发送；断网、超时和限流会自动重试，重启后继续。",
        "pending": "等待",
        "retrying": "重试中",
        "failed": "失败",
        "sent": "成功",
        "attempts": "尝试次数",
        "error": "错误",
        "updated": "更新时间",
        "retry_failed": "重新发送失败项",
        "retry_queued": "失败项已重新排队",
        "no_failed": "没有需要重试的失败项",
        "log_title": "可读运行记录",
        "log_note": "只显示最近记录；Token 和密码不会显示在这里。",
        "clear_view": "清空显示",
        "about_title": "UnknowCornbot Desktop",
        "about_text": "原生桌面控制中心\n可靠发送 · 本地 AI · 四语界面\n\n关闭本窗口将安全停止机器人。",
        "setup_title": "首次配置",
        "setup_text": "填写必要信息后即可启动。敏感内容仅保存在本机 .env。",
        "bot_token": "BotFather Token",
        "admin_ids": "管理员数字 ID（逗号分隔）",
        "chat_id": "初始群 ID（可留空）",
        "password": "本机控制密码",
        "finish_setup": "保存并启动",
        "setup_incomplete": "请完成 Token、管理员 ID 和密码。",
        "setup_failed": "配置保存失败",
        "confirm_remove": "确定移除这个用户吗？",
        "confirm_stop": "停止机器人服务？窗口仍会保持打开。",
        "service_error": "启动失败",
        "view_details": "详情",
        "training": "模型训练", "samples": "训练样本", "jobs": "训练任务", "user_input": "用户输入",
        "ideal_reply": "理想回复", "add_sample": "添加样本", "delete_sample": "删除样本", "save_selection": "保存所选样本",
        "selected_count": "已选 {count} 条", "job_name": "任务名称", "base_model": "Hugging Face 基础模型",
        "output_model": "输出模型名", "create_job": "创建任务快照", "start_training": "开始训练", "training_runtime": "训练环境",
        "checking": "检查中…", "choose_item": "请先选择一项", "job_created": "任务快照已创建", "training_started": "训练已启动",
        "training_log": "训练状态与日志", "sample_added": "样本已添加", "selection_saved": "样本选择已保存",
    },
    "en": {
        "app_title": "UnknowCornbot Control Center", "subtitle": "Telegram automation and local AI management",
        "overview": "Overview", "bot": "Bot Settings", "targets": "Target Lists", "llm": "Local AI",
        "delivery": "Reliable Delivery", "logs": "Runtime Logs", "about": "About", "language": "Interface language",
        "service": "Bot service", "telegram": "Telegram", "ollama": "Ollama", "active_group": "Active group",
        "online": "Running", "offline": "Stopped", "starting": "Starting", "stopping": "Stopping",
        "available": "Available", "unavailable": "Unavailable", "not_selected": "Not selected", "refresh": "Refresh",
        "start": "Start service", "stop": "Stop service", "status_hint": "Status refreshes automatically. No terminal required.",
        "quick_status": "Live status", "llm_status": "AI generation status", "outbox_waiting": "Waiting",
        "outbox_failed": "Permanent failures", "outbox_sent": "Sent", "settings_title": "Group auto reply",
        "select_group": "Enabled group", "auto_reply": "Enable 🤡 auto reply", "cooldown": "Group cooldown (seconds)",
        "save": "Save settings", "saved": "Saved", "invalid": "Invalid input", "clown_targets": "🤡 Targets",
        "llm_targets": "AI target users", "name": "Name", "user_id": "User ID", "remove": "Remove", "empty": "List is empty",
        "target_help": "To add a target, reply to the user in Telegram and send the corresponding command.",
        "llm_enabled": "Enable local AI replies", "endpoint": "Local endpoint", "model": "Model name",
        "trigger": "Trigger mode", "cooldown_llm": "AI cooldown (seconds)", "max_chars": "Maximum reply length",
        "system_prompt": "System prompt", "test_connection": "Test connection", "connection_ok": "Model connection is healthy",
        "connection_failed": "Model is unavailable or not installed", "mention": "Mention or reply to bot",
        "targets_only": "Target users only", "mention_targets": "Mention, reply, or target users", "all_messages": "All regular messages",
        "delivery_title": "Persistent SQLite outbox", "delivery_note": "Replies are stored before sending. Temporary failures retry automatically and survive restarts.",
        "pending": "Pending", "retrying": "Retrying", "failed": "Failed", "sent": "Sent", "attempts": "Attempts",
        "error": "Error", "updated": "Updated", "retry_failed": "Retry failed items", "retry_queued": "Failed items re-queued",
        "no_failed": "No failed items to retry", "log_title": "Readable runtime activity",
        "log_note": "Only recent events are shown. Tokens and passwords are never displayed here.", "clear_view": "Clear view",
        "about_title": "UnknowCornbot Desktop", "about_text": "Native desktop control center\nReliable delivery · Local AI · Four languages\n\nClosing this window safely stops the bot.",
        "setup_title": "First-time setup", "setup_text": "Enter the required values to start. Secrets stay in the local .env file.",
        "bot_token": "BotFather token", "admin_ids": "Administrator numeric IDs (comma-separated)", "chat_id": "Initial group ID (optional)",
        "password": "Local control password", "finish_setup": "Save and start", "setup_incomplete": "Complete the token, administrator ID, and password.",
        "setup_failed": "Could not save configuration", "confirm_remove": "Remove this user?", "confirm_stop": "Stop the bot service? The window will stay open.",
        "service_error": "Startup failed", "view_details": "Details",
        "training": "Model Training", "samples": "Training Samples", "jobs": "Training Jobs", "user_input": "User input",
        "ideal_reply": "Ideal reply", "add_sample": "Add sample", "delete_sample": "Delete sample", "save_selection": "Save selection",
        "selected_count": "{count} selected", "job_name": "Job name", "base_model": "Hugging Face base model",
        "output_model": "Output model name", "create_job": "Create job snapshot", "start_training": "Start training", "training_runtime": "Training environment",
        "checking": "Checking…", "choose_item": "Select an item first", "job_created": "Job snapshot created", "training_started": "Training started",
        "training_log": "Training status and log", "sample_added": "Sample added", "selection_saved": "Sample selection saved",
    },
    "ru": {
        "app_title": "Центр управления UnknowCornbot", "subtitle": "Автоматизация Telegram и локальный ИИ",
        "overview": "Обзор", "bot": "Настройки бота", "targets": "Списки целей", "llm": "Локальный ИИ",
        "delivery": "Надёжная отправка", "logs": "Журнал", "about": "О программе", "language": "Язык интерфейса",
        "service": "Служба бота", "telegram": "Telegram", "ollama": "Ollama", "active_group": "Активная группа",
        "online": "Работает", "offline": "Остановлен", "starting": "Запуск", "stopping": "Остановка",
        "available": "Доступно", "unavailable": "Недоступно", "not_selected": "Не выбрано", "refresh": "Обновить",
        "start": "Запустить", "stop": "Остановить", "status_hint": "Статус обновляется автоматически. Терминал не нужен.",
        "quick_status": "Текущий статус", "llm_status": "Статус генерации ИИ", "outbox_waiting": "Ожидают",
        "outbox_failed": "Постоянные ошибки", "outbox_sent": "Отправлено", "settings_title": "Автоответ в группе",
        "select_group": "Активная группа", "auto_reply": "Включить 🤡 автоответ", "cooldown": "Пауза группы (сек.)",
        "save": "Сохранить", "saved": "Сохранено", "invalid": "Неверные данные", "clown_targets": "🤡 Цели",
        "llm_targets": "Целевые пользователи ИИ", "name": "Имя", "user_id": "ID пользователя", "remove": "Удалить", "empty": "Список пуст",
        "target_help": "Для добавления ответьте пользователю в Telegram и отправьте соответствующую команду.",
        "llm_enabled": "Включить ответы локального ИИ", "endpoint": "Локальный адрес", "model": "Модель", "trigger": "Режим запуска",
        "cooldown_llm": "Пауза ИИ (сек.)", "max_chars": "Макс. длина ответа", "system_prompt": "Системный промпт",
        "test_connection": "Проверить соединение", "connection_ok": "Модель доступна", "connection_failed": "Модель недоступна или не установлена",
        "mention": "Упоминание или ответ боту", "targets_only": "Только целевые пользователи",
        "mention_targets": "Упоминание, ответ или цели", "all_messages": "Все обычные сообщения",
        "delivery_title": "Постоянная очередь SQLite", "delivery_note": "Ответ сохраняется до отправки. Временные ошибки повторяются даже после перезапуска.",
        "pending": "Ожидает", "retrying": "Повтор", "failed": "Ошибка", "sent": "Успешно", "attempts": "Попытки",
        "error": "Ошибка", "updated": "Обновлено", "retry_failed": "Повторить ошибки", "retry_queued": "Ошибки поставлены в очередь",
        "no_failed": "Нет ошибок для повтора", "log_title": "Понятный журнал работы", "log_note": "Показаны последние события. Токены и пароли скрыты.",
        "clear_view": "Очистить вид", "about_title": "UnknowCornbot Desktop",
        "about_text": "Нативный центр управления\nНадёжная отправка · Локальный ИИ · Четыре языка\n\nЗакрытие окна безопасно остановит бота.",
        "setup_title": "Первоначальная настройка", "setup_text": "Введите необходимые данные. Секреты сохраняются только в локальном .env.",
        "bot_token": "Токен BotFather", "admin_ids": "Числовые ID администраторов через запятую", "chat_id": "ID группы (необязательно)",
        "password": "Локальный пароль", "finish_setup": "Сохранить и запустить", "setup_incomplete": "Заполните токен, ID администратора и пароль.",
        "setup_failed": "Не удалось сохранить настройки", "confirm_remove": "Удалить пользователя?", "confirm_stop": "Остановить бота? Окно останется открытым.",
        "service_error": "Ошибка запуска", "view_details": "Подробнее",
        "training": "Обучение модели", "samples": "Обучающие примеры", "jobs": "Задачи обучения", "user_input": "Ввод пользователя",
        "ideal_reply": "Идеальный ответ", "add_sample": "Добавить пример", "delete_sample": "Удалить пример", "save_selection": "Сохранить выбор",
        "selected_count": "Выбрано: {count}", "job_name": "Название задачи", "base_model": "Базовая модель Hugging Face",
        "output_model": "Имя выходной модели", "create_job": "Создать снимок задачи", "start_training": "Начать обучение", "training_runtime": "Среда обучения",
        "checking": "Проверка…", "choose_item": "Сначала выберите элемент", "job_created": "Снимок задачи создан", "training_started": "Обучение запущено",
        "training_log": "Статус и журнал обучения", "sample_added": "Пример добавлен", "selection_saved": "Выбор примеров сохранён",
    },
    "fa": {
        "app_title": "مرکز کنترل UnknowCornbot", "subtitle": "مدیریت خودکار تلگرام و هوش مصنوعی محلی",
        "overview": "نمای کلی", "bot": "تنظیمات ربات", "targets": "فهرست هدف‌ها", "llm": "هوش مصنوعی محلی",
        "delivery": "ارسال مطمئن", "logs": "گزارش اجرا", "about": "درباره", "language": "زبان رابط",
        "service": "سرویس ربات", "telegram": "تلگرام", "ollama": "Ollama", "active_group": "گروه فعال",
        "online": "در حال اجرا", "offline": "متوقف", "starting": "در حال راه‌اندازی", "stopping": "در حال توقف",
        "available": "در دسترس", "unavailable": "در دسترس نیست", "not_selected": "انتخاب نشده", "refresh": "به‌روزرسانی",
        "start": "راه‌اندازی سرویس", "stop": "توقف سرویس", "status_hint": "وضعیت خودکار تازه می‌شود؛ نیازی به ترمینال نیست.",
        "quick_status": "وضعیت زنده", "llm_status": "وضعیت تولید هوش مصنوعی", "outbox_waiting": "در انتظار",
        "outbox_failed": "خطای دائمی", "outbox_sent": "ارسال‌شده", "settings_title": "پاسخ خودکار گروه",
        "select_group": "گروه فعال", "auto_reply": "فعال‌سازی پاسخ خودکار 🤡", "cooldown": "فاصله گروه (ثانیه)",
        "save": "ذخیره", "saved": "ذخیره شد", "invalid": "ورودی نامعتبر", "clown_targets": "هدف‌های 🤡",
        "llm_targets": "کاربران هدف هوش مصنوعی", "name": "نام", "user_id": "شناسه کاربر", "remove": "حذف", "empty": "فهرست خالی است",
        "target_help": "برای افزودن هدف، در تلگرام به پیام کاربر پاسخ دهید و فرمان مربوط را بفرستید.",
        "llm_enabled": "فعال‌سازی پاسخ‌های هوش مصنوعی محلی", "endpoint": "نشانی محلی", "model": "نام مدل", "trigger": "روش فعال‌سازی",
        "cooldown_llm": "فاصله هوش مصنوعی (ثانیه)", "max_chars": "بیشترین طول پاسخ", "system_prompt": "دستور سیستمی",
        "test_connection": "آزمایش اتصال", "connection_ok": "اتصال مدل برقرار است", "connection_failed": "مدل در دسترس یا نصب‌شده نیست",
        "mention": "اشاره یا پاسخ به ربات", "targets_only": "فقط کاربران هدف", "mention_targets": "اشاره، پاسخ یا کاربران هدف",
        "all_messages": "همه پیام‌های عادی", "delivery_title": "صف پایدار SQLite",
        "delivery_note": "پاسخ پیش از ارسال ذخیره می‌شود؛ خطاهای موقت خودکار تکرار می‌شوند و پس از راه‌اندازی مجدد ادامه می‌یابند.",
        "pending": "منتظر", "retrying": "تلاش دوباره", "failed": "ناموفق", "sent": "موفق", "attempts": "تعداد تلاش",
        "error": "خطا", "updated": "به‌روزرسانی", "retry_failed": "تلاش دوباره موارد ناموفق", "retry_queued": "موارد ناموفق دوباره در صف قرار گرفتند",
        "no_failed": "مورد ناموفقی برای تکرار نیست", "log_title": "گزارش خوانای اجرا", "log_note": "فقط رویدادهای اخیر نمایش داده می‌شوند؛ توکن و رمز عبور پنهان می‌مانند.",
        "clear_view": "پاک‌کردن نمایش", "about_title": "UnknowCornbot Desktop",
        "about_text": "مرکز کنترل بومی دسکتاپ\nارسال مطمئن · هوش مصنوعی محلی · چهار زبان\n\nبستن پنجره ربات را ایمن متوقف می‌کند.",
        "setup_title": "راه‌اندازی نخست", "setup_text": "اطلاعات لازم را وارد کنید. داده‌های محرمانه فقط در فایل محلی .env می‌مانند.",
        "bot_token": "توکن BotFather", "admin_ids": "شناسه‌های عددی مدیران با ویرگول", "chat_id": "شناسه گروه (اختیاری)",
        "password": "رمز کنترل محلی", "finish_setup": "ذخیره و راه‌اندازی", "setup_incomplete": "توکن، شناسه مدیر و رمز را تکمیل کنید.",
        "setup_failed": "ذخیره تنظیمات ناموفق بود", "confirm_remove": "این کاربر حذف شود؟", "confirm_stop": "سرویس ربات متوقف شود؟ پنجره باز می‌ماند.",
        "service_error": "راه‌اندازی ناموفق", "view_details": "جزئیات",
        "training": "آموزش مدل", "samples": "نمونه‌های آموزشی", "jobs": "کارهای آموزش", "user_input": "ورودی کاربر",
        "ideal_reply": "پاسخ ایده‌آل", "add_sample": "افزودن نمونه", "delete_sample": "حذف نمونه", "save_selection": "ذخیره انتخاب",
        "selected_count": "{count} مورد انتخاب شده", "job_name": "نام کار", "base_model": "مدل پایه Hugging Face",
        "output_model": "نام مدل خروجی", "create_job": "ساخت تصویر کار", "start_training": "شروع آموزش", "training_runtime": "محیط آموزش",
        "checking": "در حال بررسی…", "choose_item": "ابتدا یک مورد را انتخاب کنید", "job_created": "تصویر کار ساخته شد", "training_started": "آموزش آغاز شد",
        "training_log": "وضعیت و گزارش آموزش", "sample_added": "نمونه افزوده شد", "selection_saved": "انتخاب نمونه‌ها ذخیره شد",
    },
}


def tr(language: str, key: str) -> str:
    return T.get(language, T["en"]).get(key, T["en"].get(key, key))


def desktop_work_area(root: tk.Tk) -> tuple[int, int, int, int]:
    """Return the usable desktop rectangle, excluding the Windows taskbar."""
    screen = (0, 0, root.winfo_screenwidth(), root.winfo_screenheight())
    if os.name != "nt":
        return screen
    try:
        import ctypes
        from ctypes import wintypes

        rect = wintypes.RECT()
        spi_getworkarea = 0x0030
        if ctypes.windll.user32.SystemParametersInfoW(
            spi_getworkarea, 0, ctypes.byref(rect), 0
        ):
            width = rect.right - rect.left
            height = rect.bottom - rect.top
            if width > 0 and height > 0:
                return rect.left, rect.top, width, height
    except (AttributeError, OSError):
        LOGGER.debug("Unable to read the Windows desktop work area", exc_info=True)
    return screen


def initial_window_geometry(
    work_area: tuple[int, int, int, int],
) -> tuple[int, int, int, int]:
    """Choose a centered window that remains inside the usable desktop."""
    work_x, work_y, work_width, work_height = work_area
    window_width = max(640, min(1420, work_width - 64))
    window_height = max(480, min(760, work_height - 96))
    window_x = work_x + max(0, (work_width - window_width) // 2)
    window_y = work_y + max(0, (work_height - window_height) // 2)
    return window_width, window_height, window_x, window_y


class BotService:
    def __init__(self, events: queue.Queue[tuple[str, Any]]) -> None:
        self.events = events
        self.store: SQLiteStore | None = None
        self.thread: threading.Thread | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.stop_event: asyncio.Event | None = None
        self.delivery_worker: ReliableDeliveryWorker | None = None
        self.training_executor: TrainingExecutor | None = None
        self.state = "offline"
        self.error: str | None = None

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.state = "starting"
        self.error = None
        self.events.put(("service", self.state))
        self.thread = threading.Thread(target=self._run, name="bot-desktop-service", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        try:
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
            self.loop.run_until_complete(self._serve())
        except Exception as exc:
            LOGGER.exception("Desktop bot service failed")
            self.error = f"{type(exc).__name__}: {exc}"
            self.events.put(("error", self.error))
        finally:
            self.state = "offline"
            self.events.put(("service", self.state))
            if self.loop is not None:
                self.loop.close()
                self.loop = None

    async def _serve(self) -> None:
        # HTTPX request URLs contain the Telegram Bot token. Keep transport
        # chatter out of the user-visible log while retaining warnings/errors.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        settings = load_settings()
        self.store = SQLiteStore(
            settings.database_path,
            settings.legacy_targets_path,
            settings.initial_target_chat_id,
        )
        self.training_executor = TrainingExecutor(self.store.path.parent)
        telegram = build_telegram_application(settings, self.store)
        self.stop_event = asyncio.Event()
        await telegram.initialize()
        delivery_task: asyncio.Task[Any] | None = None
        try:
            if telegram.updater is None:
                raise RuntimeError("python-telegram-bot updater is unavailable")
            self.delivery_worker = ReliableDeliveryWorker(self.store, telegram.bot)
            telegram.bot_data["delivery_worker"] = self.delivery_worker
            LOGGER.info("Desktop delivery ready: outbox-only transport registered")
            delivery_task = asyncio.create_task(
                self.delivery_worker.run(), name="telegram-reliable-delivery"
            )
            await telegram.updater.start_polling(allowed_updates=Update.ALL_TYPES)
            await telegram.start()
            self.state = "online"
            self.events.put(("service", self.state))
            await self.stop_event.wait()
        finally:
            if delivery_task is not None:
                delivery_task.cancel()
                try:
                    await delivery_task
                except asyncio.CancelledError:
                    pass
            if telegram.updater and telegram.updater.running:
                await telegram.updater.stop()
            if telegram.running:
                await telegram.stop()
            await telegram.shutdown()
            telegram.bot_data.pop("delivery_worker", None)
            self.delivery_worker = None
            self.stop_event = None

    def stop(self) -> None:
        if self.loop is not None and self.stop_event is not None:
            self.state = "stopping"
            self.events.put(("service", self.state))
            self.loop.call_soon_threadsafe(self.stop_event.set)

    def wake_delivery(self) -> None:
        if self.loop is not None and self.delivery_worker is not None:
            self.loop.call_soon_threadsafe(self.delivery_worker.wake)


class DesktopApp:
    NAV_KEYS = ("overview", "bot", "targets", "llm", "delivery", "training", "logs", "about")

    def __init__(
        self,
        root_path: Path,
        log_path: Path,
        *,
        start_ollama: Callable[[Path], bool] | None = None,
    ) -> None:
        self.root_path = root_path
        self.log_path = log_path
        self.env_path = root_path / ".env"
        self.settings_path = root_path / "data" / "desktop-ui.json"
        self.start_ollama_callback = start_ollama
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.service = BotService(self.events)
        self.language = self._load_language()
        self.current_page = "overview"
        self.ollama_state: bool | None = None
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(tr(self.language, "app_title"))
        window_width, window_height, window_x, window_y = initial_window_geometry(
            desktop_work_area(self.root)
        )
        self.root.geometry(
            f"{window_width}x{window_height}+{window_x}+{window_y}"
        )
        self.root.minsize(min(960, window_width), min(640, window_height))
        self.root.configure(bg=COLORS["window"])
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self._configure_icon()
        self._configure_styles()
        self._build_shell()
        self.root.deiconify()
        self.root.after(150, self._poll_events)
        self.root.after(1000, self._refresh_tick)

        if setup_state(self.env_path)["configured"]:
            self._start_background_services()
        else:
            self.current_page = "setup"
            self._show_setup()

    def _load_language(self) -> str:
        try:
            value = json.loads(self.settings_path.read_text(encoding="utf-8"))
            language = str(value.get("language", "zh"))
        except (OSError, ValueError, TypeError):
            language = "zh"
        return language if language in LANGUAGES else "zh"

    def _save_language(self) -> None:
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.settings_path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"language": self.language}), encoding="utf-8")
        os.replace(temporary, self.settings_path)

    def _configure_icon(self) -> None:
        try:
            ico = RESOURCE_ROOT / "assets" / "app_icon.ico"
            png = RESOURCE_ROOT / "assets" / "app_icon.png"
            if ico.is_file():
                self.root.iconbitmap(default=str(ico))
            if png.is_file():
                self.icon_image = tk.PhotoImage(file=str(png))
                self.root.iconphoto(True, self.icon_image)
        except tk.TclError:
            LOGGER.warning("Unable to set desktop icon", exc_info=True)

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TFrame", background=COLORS["window"])
        style.configure("Panel.TFrame", background=COLORS["panel"])
        style.configure("TLabel", background=COLORS["window"], foreground=COLORS["text"], font=("Segoe UI", 10))
        style.configure("Title.TLabel", font=("Segoe UI Semibold", 22), foreground=COLORS["text"])
        style.configure("Subtitle.TLabel", font=("Segoe UI", 10), foreground=COLORS["muted"])
        style.configure("CardTitle.TLabel", background=COLORS["panel"], foreground=COLORS["muted"], font=("Segoe UI", 9))
        style.configure("CardValue.TLabel", background=COLORS["panel"], foreground=COLORS["text"], font=("Segoe UI Semibold", 17))
        style.configure("TButton", background=COLORS["panel_alt"], foreground=COLORS["text"], borderwidth=0, padding=(12, 8), font=("Segoe UI Semibold", 9))
        style.map("TButton", background=[("active", COLORS["accent_dark"]), ("disabled", COLORS["border"])])
        style.configure("Accent.TButton", background=COLORS["accent"], foreground="#071013")
        style.map("Accent.TButton", background=[("active", "#7fe9df")])
        style.configure("Danger.TButton", background="#632c3a", foreground="#ffdce1")
        style.configure("TCheckbutton", background=COLORS["panel"], foreground=COLORS["text"], font=("Segoe UI", 10))
        style.map("TCheckbutton", background=[("active", COLORS["panel"])])
        style.configure("TEntry", fieldbackground=COLORS["panel_alt"], foreground=COLORS["text"], insertcolor=COLORS["text"], bordercolor=COLORS["border"], padding=7)
        style.configure("TCombobox", fieldbackground=COLORS["panel_alt"], background=COLORS["panel_alt"], foreground=COLORS["text"], arrowcolor=COLORS["text"], padding=6)
        style.configure("Treeview", background=COLORS["panel"], fieldbackground=COLORS["panel"], foreground=COLORS["text"], rowheight=30, borderwidth=0)
        style.configure("Treeview.Heading", background=COLORS["panel_alt"], foreground=COLORS["text"], relief="flat", font=("Segoe UI Semibold", 9))
        style.map("Treeview", background=[("selected", COLORS["accent_dark"])])
        style.configure("TNotebook", background=COLORS["window"], borderwidth=0)
        style.configure("TNotebook.Tab", background=COLORS["panel_alt"], foreground=COLORS["muted"], padding=(14, 8))
        style.map("TNotebook.Tab", background=[("selected", COLORS["accent_dark"])], foreground=[("selected", COLORS["text"])])

    def _build_shell(self) -> None:
        for child in self.root.winfo_children():
            child.destroy()
        self.sidebar = tk.Frame(self.root, bg=COLORS["sidebar"], width=230)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        brand = tk.Frame(self.sidebar, bg=COLORS["sidebar"], padx=16, pady=14)
        brand.pack(fill="x")
        if hasattr(self, "icon_image"):
            small = self.icon_image.subsample(max(1, self.icon_image.width() // 54))
            self.brand_icon = small
            tk.Label(brand, image=small, bg=COLORS["sidebar"]).pack(anchor="w")
        tk.Label(brand, text="UnknowCornbot", bg=COLORS["sidebar"], fg=COLORS["text"], font=("Segoe UI Semibold", 15)).pack(anchor="w", pady=(8, 0))
        tk.Label(brand, text=tr(self.language, "subtitle"), bg=COLORS["sidebar"], fg=COLORS["muted"], font=("Segoe UI", 8), wraplength=185, justify="left").pack(anchor="w", pady=(2, 5))
        self.nav_buttons: dict[str, tk.Button] = {}
        for key in self.NAV_KEYS:
            button = tk.Button(
                self.sidebar,
                text=tr(self.language, key),
                command=lambda page=key: self.show_page(page),
                bg=COLORS["sidebar"], fg=COLORS["muted"], activebackground=COLORS["panel_alt"],
                activeforeground=COLORS["text"], relief="flat", bd=0, padx=20, pady=7,
                anchor="e" if self.language == "fa" else "w", font=("Segoe UI Semibold", 10), cursor="hand2",
            )
            button.pack(fill="x", padx=10, pady=0)
            self.nav_buttons[key] = button
        right = tk.Frame(self.root, bg=COLORS["window"])
        right.pack(side="left", fill="both", expand=True)
        top = tk.Frame(right, bg=COLORS["window"], padx=28, pady=20)
        top.pack(fill="x")
        self.header_title = tk.Label(top, text="", bg=COLORS["window"], fg=COLORS["text"], font=("Segoe UI Semibold", 20))
        self.header_title.pack(side="left")
        self.status_chip = tk.Label(top, text=tr(self.language, "offline"), bg="#422734", fg="#ffd5dc", padx=12, pady=6, font=("Segoe UI Semibold", 9))
        self.status_chip.pack(side="right")
        language_area = tk.Frame(top, bg=COLORS["window"])
        language_area.pack(side="right", padx=(0, 12))
        tk.Label(language_area, text=tr(self.language, "language"), bg=COLORS["window"], fg=COLORS["muted"], font=("Segoe UI", 8)).pack(side="left", padx=(0, 6))
        self.language_box = ttk.Combobox(language_area, state="readonly", width=11, values=list(LANGUAGES.values()))
        self.language_box.set(LANGUAGES[self.language])
        self.language_box.pack(side="left")
        self.language_box.bind("<<ComboboxSelected>>", self._change_language)
        self.content = tk.Frame(right, bg=COLORS["window"], padx=28, pady=2)
        self.content.pack(fill="both", expand=True)
        if self.current_page == "setup":
            self._show_setup()
        else:
            self.show_page(self.current_page)

    def _change_language(self, _: Any = None) -> None:
        selected = self.language_box.get()
        self.language = next((code for code, label in LANGUAGES.items() if label == selected), "en")
        self._save_language()
        self.root.title(tr(self.language, "app_title"))
        self._build_shell()

    def _clear_content(self) -> None:
        for child in self.content.winfo_children():
            child.destroy()

    def _heading(self, title_key: str, note_key: str | None = None) -> None:
        self.header_title.config(text=tr(self.language, title_key))
        if note_key:
            ttk.Label(self.content, text=tr(self.language, note_key), style="Subtitle.TLabel", wraplength=820).pack(anchor="e" if self.language == "fa" else "w", pady=(0, 16))

    def _panel(self, parent: tk.Widget | None = None, **pack: Any) -> tk.Frame:
        frame = tk.Frame(parent or self.content, bg=COLORS["panel"], highlightbackground=COLORS["border"], highlightthickness=1, padx=18, pady=16)
        frame.pack(**({"fill": "x", "pady": 8} | pack))
        return frame

    def show_page(self, page: str) -> None:
        if page not in self.NAV_KEYS:
            page = "overview"
        self.current_page = page
        self._clear_content()
        for key, button in self.nav_buttons.items():
            button.configure(bg=COLORS["panel_alt"] if key == page else COLORS["sidebar"], fg=COLORS["text"] if key == page else COLORS["muted"])
        getattr(self, f"_show_{page}")()

    def _show_overview(self) -> None:
        self._heading("overview", "status_hint")
        cards = tk.Frame(self.content, bg=COLORS["window"])
        cards.pack(fill="x", pady=(0, 8))
        self.overview_values: dict[str, tk.Label] = {}
        for index, key in enumerate(("service", "telegram", "ollama", "active_group")):
            card = tk.Frame(cards, bg=COLORS["panel"], highlightbackground=COLORS["border"], highlightthickness=1, padx=16, pady=14)
            card.grid(row=0, column=index, padx=(0, 10), sticky="nsew")
            cards.grid_columnconfigure(index, weight=1)
            tk.Label(card, text=tr(self.language, key), bg=COLORS["panel"], fg=COLORS["muted"], font=("Segoe UI", 9)).pack(anchor="e" if self.language == "fa" else "w")
            value = tk.Label(
                card,
                text="—",
                bg=COLORS["panel"],
                fg=COLORS["text"],
                font=("Segoe UI Semibold", 15),
                wraplength=190,
                justify="right" if self.language == "fa" else "left",
            )
            value.pack(anchor="e" if self.language == "fa" else "w", pady=(8, 0))
            self.overview_values[key] = value
        panel = self._panel()
        tk.Label(panel, text=tr(self.language, "quick_status"), bg=COLORS["panel"], fg=COLORS["text"], font=("Segoe UI Semibold", 13)).pack(anchor="e" if self.language == "fa" else "w")
        self.live_status = tk.Label(panel, text="—", bg=COLORS["panel"], fg=COLORS["muted"], font=("Segoe UI", 10), justify="right" if self.language == "fa" else "left")
        self.live_status.pack(anchor="e" if self.language == "fa" else "w", pady=(10, 14))
        actions = tk.Frame(panel, bg=COLORS["panel"])
        actions.pack(fill="x")
        ttk.Button(actions, text=tr(self.language, "start"), style="Accent.TButton", command=self._start_background_services).pack(side="left")
        ttk.Button(actions, text=tr(self.language, "stop"), style="Danger.TButton", command=self._stop_service).pack(side="left", padx=8)
        ttk.Button(actions, text=tr(self.language, "refresh"), command=self.refresh_current).pack(side="left")
        self._refresh_overview()

    def _show_bot(self) -> None:
        self._heading("bot")
        panel = self._panel()
        tk.Label(panel, text=tr(self.language, "settings_title"), bg=COLORS["panel"], fg=COLORS["text"], font=("Segoe UI Semibold", 13)).pack(anchor="e" if self.language == "fa" else "w", pady=(0, 14))
        self.chat_map: dict[str, int | None] = {tr(self.language, "not_selected"): None}
        store = self.service.store
        if store:
            for chat in store.chats():
                self.chat_map[f"{chat['title']}  ({chat['chat_id']})"] = int(chat["chat_id"])
        self.chat_var = tk.StringVar(value=next(iter(self.chat_map)))
        self.reply_enabled_var = tk.BooleanVar(value=False)
        self.cooldown_var = tk.StringVar(value="30")
        self._field(panel, "select_group", ttk.Combobox(panel, textvariable=self.chat_var, state="readonly", values=list(self.chat_map)))
        ttk.Checkbutton(panel, text=tr(self.language, "auto_reply"), variable=self.reply_enabled_var).pack(anchor="e" if self.language == "fa" else "w", pady=8)
        self._field(panel, "cooldown", ttk.Entry(panel, textvariable=self.cooldown_var, width=20))
        self.bot_status = tk.Label(panel, text="", bg=COLORS["panel"], fg=COLORS["success"])
        self.bot_status.pack(anchor="e" if self.language == "fa" else "w", pady=6)
        ttk.Button(panel, text=tr(self.language, "save"), style="Accent.TButton", command=self._save_bot_settings).pack(anchor="e" if self.language == "fa" else "w", pady=(8, 0))
        self._load_bot_settings()

    def _field(self, parent: tk.Widget, key: str, widget: tk.Widget) -> None:
        tk.Label(parent, text=tr(self.language, key), bg=COLORS["panel"], fg=COLORS["muted"], font=("Segoe UI", 9)).pack(anchor="e" if self.language == "fa" else "w", pady=(6, 4))
        widget.pack(fill="x")

    def _show_targets(self) -> None:
        self._heading("targets", "target_help")
        notebook = ttk.Notebook(self.content)
        notebook.pack(fill="both", expand=True, pady=8)
        for kind, title in (("clown", "clown_targets"), ("llm", "llm_targets")):
            frame = tk.Frame(notebook, bg=COLORS["panel"], padx=14, pady=14)
            notebook.add(frame, text=tr(self.language, title))
            tree = ttk.Treeview(frame, columns=("name", "id"), show="headings", height=13)
            tree.heading("name", text=tr(self.language, "name")); tree.heading("id", text=tr(self.language, "user_id"))
            tree.column("name", width=380); tree.column("id", width=220)
            tree.pack(fill="both", expand=True)
            store = self.service.store
            items = (store.targets() if kind == "clown" else store.llm_targets()) if store else {}
            for user_id, name in items.items():
                tree.insert("", "end", iid=str(user_id), values=(name, user_id))
            ttk.Button(frame, text=tr(self.language, "remove"), style="Danger.TButton", command=lambda k=kind, t=tree: self._remove_target(k, t)).pack(anchor="e", pady=(10, 0))

    def _show_llm(self) -> None:
        self._heading("llm")
        panel = self._panel()
        self.llm_enabled_var = tk.BooleanVar(value=False)
        self.llm_endpoint_var = tk.StringVar()
        self.llm_model_var = tk.StringVar()
        self.llm_trigger_var = tk.StringVar()
        self.llm_cooldown_var = tk.StringVar()
        self.llm_max_var = tk.StringVar()
        ttk.Checkbutton(panel, text=tr(self.language, "llm_enabled"), variable=self.llm_enabled_var).pack(anchor="e" if self.language == "fa" else "w", pady=(0, 8))
        self._field(panel, "endpoint", ttk.Entry(panel, textvariable=self.llm_endpoint_var))
        self._field(panel, "model", ttk.Entry(panel, textvariable=self.llm_model_var))
        self.trigger_values = {
            tr(self.language, "mention"): "mention_or_reply",
            tr(self.language, "targets_only"): "targets_only",
            tr(self.language, "mention_targets"): "mention_reply_or_targets",
            tr(self.language, "all_messages"): "all_messages",
        }
        self._field(panel, "trigger", ttk.Combobox(panel, textvariable=self.llm_trigger_var, state="readonly", values=list(self.trigger_values)))
        row = tk.Frame(panel, bg=COLORS["panel"]); row.pack(fill="x")
        left = tk.Frame(row, bg=COLORS["panel"]); left.pack(side="left", fill="x", expand=True, padx=(0, 8))
        right = tk.Frame(row, bg=COLORS["panel"]); right.pack(side="left", fill="x", expand=True)
        self._field(left, "cooldown_llm", ttk.Entry(left, textvariable=self.llm_cooldown_var))
        self._field(right, "max_chars", ttk.Entry(right, textvariable=self.llm_max_var))
        tk.Label(panel, text=tr(self.language, "system_prompt"), bg=COLORS["panel"], fg=COLORS["muted"], font=("Segoe UI", 9)).pack(anchor="e" if self.language == "fa" else "w", pady=(8, 4))
        self.prompt_text = tk.Text(panel, height=7, bg=COLORS["panel_alt"], fg=COLORS["text"], insertbackground=COLORS["text"], relief="flat", padx=9, pady=8, wrap="word", font=("Segoe UI", 10))
        self.prompt_text.pack(fill="both", expand=True)
        actions = tk.Frame(panel, bg=COLORS["panel"]); actions.pack(fill="x", pady=(12, 0))
        ttk.Button(actions, text=tr(self.language, "save"), style="Accent.TButton", command=self._save_llm_settings).pack(side="left")
        ttk.Button(actions, text=tr(self.language, "test_connection"), command=self._test_llm).pack(side="left", padx=8)
        self.llm_result = tk.Label(actions, text="", bg=COLORS["panel"], fg=COLORS["muted"]); self.llm_result.pack(side="left", padx=8)
        self._load_llm_settings()

    def _show_delivery(self) -> None:
        self._heading("delivery", "delivery_note")
        summary_frame = tk.Frame(self.content, bg=COLORS["window"]); summary_frame.pack(fill="x")
        self.delivery_values: dict[str, tk.Label] = {}
        for index, key in enumerate(("pending", "retrying", "failed", "sent")):
            card = tk.Frame(summary_frame, bg=COLORS["panel"], highlightbackground=COLORS["border"], highlightthickness=1, padx=16, pady=10)
            card.grid(row=0, column=index, padx=(0, 10), sticky="nsew"); summary_frame.grid_columnconfigure(index, weight=1)
            tk.Label(card, text=tr(self.language, key), bg=COLORS["panel"], fg=COLORS["muted"]).pack()
            label = tk.Label(card, text="0", bg=COLORS["panel"], fg=COLORS["text"], font=("Segoe UI Semibold", 17)); label.pack(pady=(4, 0))
            self.delivery_values[key] = label
        panel = self._panel(fill="both", expand=True)
        self.outbox_tree = ttk.Treeview(panel, columns=("id", "status", "attempts", "error", "updated"), show="headings", height=12)
        for column, key, width in (("id", "ID", 55), ("status", "delivery", 100), ("attempts", "attempts", 90), ("error", "error", 260), ("updated", "updated", 180)):
            self.outbox_tree.heading(column, text=key if key == "ID" else tr(self.language, key)); self.outbox_tree.column(column, width=width)
        self.outbox_tree.pack(fill="both", expand=True)
        ttk.Button(panel, text=tr(self.language, "retry_failed"), style="Accent.TButton", command=self._retry_failed).pack(anchor="e", pady=(10, 0))
        self.delivery_result = tk.Label(panel, text="", bg=COLORS["panel"], fg=COLORS["success"]); self.delivery_result.pack(anchor="e")
        self._refresh_delivery()

    def _show_training(self) -> None:
        self._heading("training")
        notebook = ttk.Notebook(self.content)
        notebook.pack(fill="both", expand=True, pady=8)

        samples_page = tk.Frame(notebook, bg=COLORS["panel"], padx=14, pady=14)
        jobs_page = tk.Frame(notebook, bg=COLORS["panel"], padx=14, pady=14)
        notebook.add(samples_page, text=tr(self.language, "samples"))
        notebook.add(jobs_page, text=tr(self.language, "jobs"))

        sample_form = tk.Frame(samples_page, bg=COLORS["panel"])
        sample_form.pack(fill="x")
        left = tk.Frame(sample_form, bg=COLORS["panel"]); left.pack(side="left", fill="both", expand=True, padx=(0, 8))
        right = tk.Frame(sample_form, bg=COLORS["panel"]); right.pack(side="left", fill="both", expand=True)
        tk.Label(left, text=tr(self.language, "user_input"), bg=COLORS["panel"], fg=COLORS["muted"]).pack(anchor="w")
        self.sample_user_text = tk.Text(left, width=1, height=3, bg=COLORS["panel_alt"], fg=COLORS["text"], insertbackground=COLORS["text"], relief="flat", wrap="word")
        self.sample_user_text.pack(fill="x", pady=(4, 8))
        tk.Label(right, text=tr(self.language, "ideal_reply"), bg=COLORS["panel"], fg=COLORS["muted"]).pack(anchor="w")
        self.sample_reply_text = tk.Text(right, width=1, height=3, bg=COLORS["panel_alt"], fg=COLORS["text"], insertbackground=COLORS["text"], relief="flat", wrap="word")
        self.sample_reply_text.pack(fill="x", pady=(4, 8))
        sample_actions = tk.Frame(samples_page, bg=COLORS["panel"]); sample_actions.pack(fill="x", pady=(0, 8))
        ttk.Button(sample_actions, text=tr(self.language, "add_sample"), style="Accent.TButton", command=self._add_training_sample).pack(side="left")
        ttk.Button(sample_actions, text=tr(self.language, "delete_sample"), style="Danger.TButton", command=self._delete_training_sample).pack(side="left", padx=8)
        ttk.Button(sample_actions, text=tr(self.language, "save_selection"), command=self._save_training_selection).pack(side="left")
        self.sample_result = tk.Label(sample_actions, text="", bg=COLORS["panel"], fg=COLORS["success"]); self.sample_result.pack(side="left", padx=10)
        self.samples_tree = ttk.Treeview(samples_page, columns=("id", "user", "reply"), show="headings", selectmode="extended", height=10)
        self.samples_tree.heading("id", text="ID"); self.samples_tree.heading("user", text=tr(self.language, "user_input")); self.samples_tree.heading("reply", text=tr(self.language, "ideal_reply"))
        self.samples_tree.column("id", width=60); self.samples_tree.column("user", width=340); self.samples_tree.column("reply", width=340)
        self.samples_tree.pack(fill="both", expand=True)

        runtime_row = tk.Frame(jobs_page, bg=COLORS["panel"]); runtime_row.pack(fill="x", pady=(0, 10))
        tk.Label(runtime_row, text=tr(self.language, "training_runtime") + ":", bg=COLORS["panel"], fg=COLORS["muted"]).pack(side="left")
        self.training_runtime_label = tk.Label(runtime_row, text=tr(self.language, "checking"), bg=COLORS["panel"], fg=COLORS["warning"])
        self.training_runtime_label.pack(side="left", padx=8)
        form = tk.Frame(jobs_page, bg=COLORS["panel"]); form.pack(fill="x")
        self.job_name_var = tk.StringVar(value="unknow-lora")
        self.job_base_var = tk.StringVar(value="meta-llama/Llama-3.2-3B-Instruct")
        self.job_output_var = tk.StringVar(value="unknowcornbot-lora")
        for column, (key, variable) in enumerate((("job_name", self.job_name_var), ("base_model", self.job_base_var), ("output_model", self.job_output_var))):
            cell = tk.Frame(form, bg=COLORS["panel"]); cell.grid(row=0, column=column, sticky="ew", padx=(0, 8)); form.grid_columnconfigure(column, weight=1)
            tk.Label(cell, text=tr(self.language, key), bg=COLORS["panel"], fg=COLORS["muted"]).pack(anchor="w")
            ttk.Entry(cell, textvariable=variable).pack(fill="x", pady=(4, 8))
        job_actions = tk.Frame(jobs_page, bg=COLORS["panel"]); job_actions.pack(fill="x", pady=(0, 8))
        ttk.Button(job_actions, text=tr(self.language, "create_job"), style="Accent.TButton", command=self._create_training_job).pack(side="left")
        ttk.Button(job_actions, text=tr(self.language, "start_training"), command=self._start_training_job).pack(side="left", padx=8)
        ttk.Button(job_actions, text=tr(self.language, "refresh"), command=self._refresh_training).pack(side="left")
        self.job_result = tk.Label(job_actions, text="", bg=COLORS["panel"], fg=COLORS["success"]); self.job_result.pack(side="left", padx=10)
        self.jobs_tree = ttk.Treeview(jobs_page, columns=("id", "name", "status", "samples", "model"), show="headings", height=7)
        for column, text, width in (("id", "ID", 45), ("name", tr(self.language, "job_name"), 170), ("status", "Status", 100), ("samples", tr(self.language, "samples"), 80), ("model", tr(self.language, "base_model"), 300)):
            self.jobs_tree.heading(column, text=text); self.jobs_tree.column(column, width=width)
        self.jobs_tree.pack(fill="both", expand=True)
        tk.Label(jobs_page, text=tr(self.language, "training_log"), bg=COLORS["panel"], fg=COLORS["muted"]).pack(anchor="w", pady=(10, 4))
        self.training_log_text = tk.Text(jobs_page, height=5, bg="#090e19", fg="#c6d1e6", relief="flat", wrap="word", font=("Cascadia Mono", 8))
        self.training_log_text.pack(fill="x")
        self._refresh_training()
        self._check_training_runtime()

    def _show_logs(self) -> None:
        self._heading("logs", "log_note")
        panel = self._panel(fill="both", expand=True)
        self.log_text = tk.Text(panel, bg="#090e19", fg="#c6d1e6", insertbackground=COLORS["text"], relief="flat", wrap="none", font=("Cascadia Mono", 9), padx=10, pady=10)
        self.log_text.pack(fill="both", expand=True)
        actions = tk.Frame(panel, bg=COLORS["panel"]); actions.pack(fill="x", pady=(10, 0))
        ttk.Button(actions, text=tr(self.language, "refresh"), command=self._refresh_logs).pack(side="left")
        ttk.Button(actions, text=tr(self.language, "clear_view"), command=lambda: self.log_text.delete("1.0", "end")).pack(side="left", padx=8)
        self._refresh_logs()

    def _show_about(self) -> None:
        self._heading("about")
        panel = self._panel(fill="both", expand=True)
        if hasattr(self, "icon_image"):
            display = self.icon_image.subsample(max(1, self.icon_image.width() // 180))
            self.about_icon = display
            tk.Label(panel, image=display, bg=COLORS["panel"]).pack(pady=(12, 18))
        tk.Label(panel, text=tr(self.language, "about_title"), bg=COLORS["panel"], fg=COLORS["text"], font=("Segoe UI Semibold", 20)).pack()
        tk.Label(panel, text=tr(self.language, "about_text"), bg=COLORS["panel"], fg=COLORS["muted"], justify="center", font=("Segoe UI", 11)).pack(pady=14)

    def _show_setup(self) -> None:
        self.current_page = "setup"
        self._clear_content()
        self.header_title.config(text=tr(self.language, "setup_title"))
        for button in self.nav_buttons.values():
            button.configure(state="disabled")
        panel = self._panel(fill="x", pady=20)
        tk.Label(panel, text=tr(self.language, "setup_text"), bg=COLORS["panel"], fg=COLORS["muted"], wraplength=720, justify="right" if self.language == "fa" else "left").pack(anchor="e" if self.language == "fa" else "w", pady=(0, 14))
        self.setup_vars = {key: tk.StringVar() for key in ("bot_token", "admin_ids", "chat_id", "password")}
        state = setup_state(self.env_path)
        self.setup_vars["chat_id"].set(str(state.get("target_chat_id") or ""))
        self._field(panel, "bot_token", ttk.Entry(panel, textvariable=self.setup_vars["bot_token"], show="•"))
        self._field(panel, "admin_ids", ttk.Entry(panel, textvariable=self.setup_vars["admin_ids"]))
        self._field(panel, "chat_id", ttk.Entry(panel, textvariable=self.setup_vars["chat_id"]))
        self._field(panel, "password", ttk.Entry(panel, textvariable=self.setup_vars["password"], show="•"))
        self.setup_result = tk.Label(panel, text="", bg=COLORS["panel"], fg=COLORS["danger"]); self.setup_result.pack(anchor="e" if self.language == "fa" else "w", pady=8)
        ttk.Button(panel, text=tr(self.language, "finish_setup"), style="Accent.TButton", command=self._save_setup).pack(anchor="e" if self.language == "fa" else "w")

    def _save_setup(self) -> None:
        values = {
            "bot_token": self.setup_vars["bot_token"].get(),
            "admin_user_ids": self.setup_vars["admin_ids"].get(),
            "target_chat_id": self.setup_vars["chat_id"].get(),
            "dashboard_password": self.setup_vars["password"].get(),
        }
        try:
            state = save_setup_configuration(self.env_path, values)
        except (SetupValidationError, OSError) as exc:
            self.setup_result.config(text=f"{tr(self.language, 'setup_failed')}: {exc}")
            return
        if not state["configured"]:
            self.setup_result.config(text=tr(self.language, "setup_incomplete"))
            return
        for button in self.nav_buttons.values():
            button.configure(state="normal")
        self.current_page = "overview"
        self.show_page("overview")
        self._start_background_services()

    def _start_background_services(self) -> None:
        self.service.start()
        if self.start_ollama_callback and self.ollama_state is None:
            def run_ollama() -> None:
                try:
                    self.ollama_state = bool(self.start_ollama_callback(self.root_path))
                except Exception:
                    LOGGER.exception("Unable to start Ollama")
                    self.ollama_state = False
                self.events.put(("ollama", self.ollama_state))
            threading.Thread(target=run_ollama, name="ollama-desktop-start", daemon=True).start()

    def _stop_service(self) -> None:
        if messagebox.askyesno(tr(self.language, "stop"), tr(self.language, "confirm_stop"), parent=self.root):
            self.service.stop()

    def _poll_events(self) -> None:
        try:
            while True:
                event, value = self.events.get_nowait()
                if event == "error":
                    messagebox.showerror(tr(self.language, "service_error"), str(value), parent=self.root)
                elif event == "callback" and callable(value):
                    try:
                        value()
                    except tk.TclError:
                        pass
                self._update_status_chip()
                if self.current_page == "overview":
                    self._refresh_overview()
                elif self.current_page == "training":
                    self._refresh_training()
                    if event == "service" and value == "online":
                        self._check_training_runtime()
        except queue.Empty:
            pass
        self.root.after(200, self._poll_events)

    def _refresh_tick(self) -> None:
        self._update_status_chip()
        if self.current_page in {"overview", "delivery"}:
            self.refresh_current()
        self.root.after(2500, self._refresh_tick)

    def _update_status_chip(self) -> None:
        state = self.service.state
        text = tr(self.language, state if state in {"online", "offline", "starting", "stopping"} else "offline")
        colors = {"online": ("#163c31", "#8affc2"), "starting": ("#45381b", "#ffdd83"), "stopping": ("#45381b", "#ffdd83"), "offline": ("#422734", "#ffd5dc")}
        background, foreground = colors.get(state, colors["offline"])
        self.status_chip.config(text=text, bg=background, fg=foreground)

    def refresh_current(self) -> None:
        if self.current_page == "overview": self._refresh_overview()
        elif self.current_page == "delivery": self._refresh_delivery()
        elif self.current_page == "logs": self._refresh_logs()

    def _refresh_overview(self) -> None:
        if not hasattr(self, "overview_values"):
            return
        state = self.service.state
        self.overview_values["service"].config(text=tr(self.language, state if state in {"online", "offline", "starting", "stopping"} else "offline"), fg=COLORS["success"] if state == "online" else COLORS["warning"])
        self.overview_values["telegram"].config(text=tr(self.language, "online" if state == "online" else "offline"))
        self.overview_values["ollama"].config(text=tr(self.language, "available" if self.ollama_state else "unavailable") if self.ollama_state is not None else "…")
        store = self.service.store
        if not store:
            self.overview_values["active_group"].config(text=tr(self.language, "not_selected")); return
        settings = store.runtime_settings(); active = settings.get("active_chat_id")
        chat = next((item for item in store.chats() if item["chat_id"] == active), None)
        self.overview_values["active_group"].config(text=str(chat["title"] if chat else tr(self.language, "not_selected")))
        llm = store.llm_generation_status(); outbox = store.outbox_summary()
        waiting = int(outbox["pending"]) + int(outbox["sending"]) + int(outbox["retry_wait"])
        self.live_status.config(text=f"{tr(self.language, 'llm_status')}: {llm['status']}\n{tr(self.language, 'outbox_waiting')}: {waiting}    {tr(self.language, 'outbox_failed')}: {outbox['failed']}    {tr(self.language, 'outbox_sent')}: {outbox['sent']}")

    def _load_bot_settings(self) -> None:
        store = self.service.store
        if not store: return
        settings = store.runtime_settings(); active = settings.get("active_chat_id")
        selected = next((label for label, value in self.chat_map.items() if value == active), next(iter(self.chat_map)))
        self.chat_var.set(selected); self.reply_enabled_var.set(bool(settings["auto_reply_enabled"])); self.cooldown_var.set(str(settings["cooldown_seconds"]))

    def _save_bot_settings(self) -> None:
        store = self.service.store
        if not store: return
        try:
            store.update_runtime_settings(self.chat_map.get(self.chat_var.get()), self.reply_enabled_var.get(), int(self.cooldown_var.get()))
            self.bot_status.config(text=tr(self.language, "saved"), fg=COLORS["success"])
        except (ValueError, TypeError):
            self.bot_status.config(text=tr(self.language, "invalid"), fg=COLORS["danger"])

    def _remove_target(self, kind: str, tree: ttk.Treeview) -> None:
        selected = tree.selection()
        if not selected or not self.service.store: return
        if not messagebox.askyesno(tr(self.language, "remove"), tr(self.language, "confirm_remove"), parent=self.root): return
        user_id = int(selected[0])
        if kind == "clown": self.service.store.remove_target(user_id)
        else: self.service.store.remove_llm_target(user_id)
        tree.delete(selected[0])

    def _load_llm_settings(self) -> None:
        store = self.service.store
        if not store: return
        settings = store.llm_settings(); self.llm_enabled_var.set(bool(settings["enabled"])); self.llm_endpoint_var.set(str(settings["endpoint"])); self.llm_model_var.set(str(settings["model"]));
        self.llm_trigger_var.set(next((label for label, value in self.trigger_values.items() if value == settings["trigger_mode"]), next(iter(self.trigger_values))))
        self.llm_cooldown_var.set(str(settings["cooldown_seconds"])); self.llm_max_var.set(str(settings["max_chars"])); self.prompt_text.insert("1.0", str(settings["system_prompt"]))

    def _save_llm_settings(self) -> None:
        store = self.service.store
        if not store: return
        try:
            store.update_llm_settings(self.llm_enabled_var.get(), self.llm_endpoint_var.get(), self.llm_model_var.get(), self.prompt_text.get("1.0", "end").strip(), int(self.llm_cooldown_var.get()), int(self.llm_max_var.get()), self.trigger_values.get(self.llm_trigger_var.get(), "mention_or_reply"), False)
            self.llm_result.config(text=tr(self.language, "saved"), fg=COLORS["success"])
        except (ValueError, TypeError):
            self.llm_result.config(text=tr(self.language, "invalid"), fg=COLORS["danger"])

    def _test_llm(self) -> None:
        self.llm_result.config(text="…", fg=COLORS["muted"])
        endpoint, model, prompt = self.llm_endpoint_var.get(), self.llm_model_var.get(), self.prompt_text.get("1.0", "end").strip()
        def worker() -> None:
            try: ok = asyncio.run(LocalOllamaProvider(endpoint, model, prompt or "test", 300).health())
            except Exception: ok = False
            self.events.put(("ollama", ok)); self.ollama_state = ok
            self.events.put(("callback", lambda: self.llm_result.config(text=tr(self.language, "connection_ok" if ok else "connection_failed"), fg=COLORS["success"] if ok else COLORS["danger"])))
        threading.Thread(target=worker, daemon=True).start()

    def _refresh_delivery(self) -> None:
        if not hasattr(self, "outbox_tree") or not self.service.store: return
        summary = self.service.store.outbox_summary()
        self.delivery_values["pending"].config(text=str(summary["pending"])); self.delivery_values["retrying"].config(text=str(int(summary["sending"]) + int(summary["retry_wait"]))); self.delivery_values["failed"].config(text=str(summary["failed"])); self.delivery_values["sent"].config(text=str(summary["sent"]))
        self.outbox_tree.delete(*self.outbox_tree.get_children())
        for item in summary["recent"]:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(item["updated_at"])))
            error = item.get("last_error_type") or ""; detail = item.get("last_error_detail") or ""
            self.outbox_tree.insert("", "end", values=(item["id"], item["status"], item["attempts"], f"{error} {detail}".strip(), stamp))

    def _retry_failed(self) -> None:
        if not self.service.store: return
        count = self.service.store.retry_failed_outbox()
        self.delivery_result.config(text=tr(self.language, "retry_queued" if count else "no_failed"))
        if count:
            self.service.wake_delivery()
        self._refresh_delivery()

    def _refresh_training(self) -> None:
        store = self.service.store
        if not store or not hasattr(self, "samples_tree"):
            return
        self.samples_tree.delete(*self.samples_tree.get_children())
        selected_ids: list[str] = []
        for sample in store.training_samples():
            item_id = str(sample["id"])
            self.samples_tree.insert("", "end", iid=item_id, values=(sample["id"], sample["user_text"], sample["assistant_text"]))
            if sample["selected_for_training"]:
                selected_ids.append(item_id)
        if selected_ids:
            self.samples_tree.selection_set(selected_ids)
        self.jobs_tree.delete(*self.jobs_tree.get_children())
        executor = self.service.training_executor
        for job in store.training_jobs():
            runtime = executor.status(int(job["id"])) if executor else {"status": job["status"]}
            self.jobs_tree.insert("", "end", iid=str(job["id"]), values=(job["id"], job["name"], runtime.get("status", job["status"]), job["sample_count"], job["base_model"]))

    def _add_training_sample(self) -> None:
        if not self.service.store:
            return
        try:
            self.service.store.add_training_sample(self.sample_user_text.get("1.0", "end").strip(), self.sample_reply_text.get("1.0", "end").strip())
        except ValueError:
            self.sample_result.config(text=tr(self.language, "invalid"), fg=COLORS["danger"]); return
        self.sample_user_text.delete("1.0", "end"); self.sample_reply_text.delete("1.0", "end")
        self.sample_result.config(text=tr(self.language, "sample_added"), fg=COLORS["success"]); self._refresh_training()

    def _delete_training_sample(self) -> None:
        if not self.service.store:
            return
        selected = self.samples_tree.selection()
        if not selected:
            self.sample_result.config(text=tr(self.language, "choose_item"), fg=COLORS["warning"]); return
        for item_id in selected:
            self.service.store.remove_training_sample(int(item_id))
        self._refresh_training()

    def _save_training_selection(self) -> None:
        if not self.service.store:
            return
        count = self.service.store.set_training_selection([int(item) for item in self.samples_tree.selection()])
        self.sample_result.config(text=f"{tr(self.language, 'selection_saved')} · {tr(self.language, 'selected_count').format(count=count)}", fg=COLORS["success"])

    def _create_training_job(self) -> None:
        if not self.service.store:
            return
        try:
            self.service.store.create_training_job(
                self.job_name_var.get(), self.job_base_var.get(), self.job_output_var.get(),
                {"epochs": 3, "learning_rate": 0.0002, "batch_size": 1, "max_length": 512, "lora_r": 8, "lora_alpha": 16},
            )
        except ValueError:
            self.job_result.config(text=tr(self.language, "invalid"), fg=COLORS["danger"]); return
        self.job_result.config(text=tr(self.language, "job_created"), fg=COLORS["success"]); self._refresh_training()

    def _check_training_runtime(self) -> None:
        executor = self.service.training_executor
        if executor is None or not hasattr(self, "training_runtime_label"):
            return
        def worker() -> None:
            result = executor.preflight(force=True)
            text = str(result.get("device") or result.get("reason") or tr(self.language, "available"))
            self.events.put(("callback", lambda: self.training_runtime_label.config(text=text, fg=COLORS["success"] if result.get("available") else COLORS["warning"])))
        threading.Thread(target=worker, name="training-preflight", daemon=True).start()

    def _start_training_job(self) -> None:
        store, executor = self.service.store, self.service.training_executor
        selected = self.jobs_tree.selection()
        if not store or not executor or not selected:
            self.job_result.config(text=tr(self.language, "choose_item"), fg=COLORS["warning"]); return
        job_id = int(selected[0]); job = store.training_job_bundle_data(job_id)
        if job is None:
            return
        self.job_result.config(text=tr(self.language, "checking"), fg=COLORS["warning"])
        def worker() -> None:
            try:
                result = executor.start(job)
                message = tr(self.language, "training_started") if result.get("status") != "blocked" else str(result.get("reason"))
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
            def finish() -> None:
                self.job_result.config(text=message, fg=COLORS["success"] if "Exception" not in message else COLORS["danger"])
                self._refresh_training()
                status = executor.status(job_id)
                log = executor.log_tail(job_id)
                self.training_log_text.delete("1.0", "end")
                self.training_log_text.insert("1.0", json.dumps(status, ensure_ascii=False, indent=2) + ("\n\n" + log if log else ""))
            self.events.put(("callback", finish))
        threading.Thread(target=worker, name=f"training-start-{job_id}", daemon=True).start()

    def _refresh_logs(self) -> None:
        if not hasattr(self, "log_text"): return
        try:
            with self.log_path.open("rb") as stream:
                stream.seek(0, os.SEEK_END); size = stream.tell(); stream.seek(max(0, size - 80_000)); text = stream.read().decode("utf-8", errors="replace")
        except OSError as exc: text = str(exc)
        self.log_text.delete("1.0", "end"); self.log_text.insert("1.0", text); self.log_text.see("end")

    def _close(self) -> None:
        self.service.stop()
        deadline = time.monotonic() + 5.0

        def wait_for_shutdown() -> None:
            thread = self.service.thread
            if thread is None or not thread.is_alive() or time.monotonic() >= deadline:
                self.root.destroy()
            else:
                self.root.after(100, wait_for_shutdown)

        wait_for_shutdown()

    def run(self) -> int:
        self.root.mainloop()
        return 0


def run_desktop(
    root_path: Path,
    log_path: Path,
    *,
    start_ollama: Callable[[Path], bool] | None = None,
) -> int:
    return DesktopApp(root_path, log_path, start_ollama=start_ollama).run()

