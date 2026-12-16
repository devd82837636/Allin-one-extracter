from __future__ import annotations

import logging
from typing import Any, Optional

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from app.config import Config
from app.db import Database
from app.export.txt import filename_for, render
from app.models import Course
from app.utils.crypto import SecretBox
from app.utils.text import esc

log = logging.getLogger(__name__)

PENDING: dict[int, dict[str, Any]] = {}

BYPASS_COMMANDS = ("/start", "/help", "/myid")


def set_pending(tg_id: int, kind: str, **extra: Any) -> None:
    PENDING[tg_id] = {"kind": kind, **extra}


def pop_pending(tg_id: int) -> Optional[dict[str, Any]]:
    return PENDING.pop(tg_id, None)


def is_admin_row(user: Any, cfg: Config) -> bool:
    if user is None:
        return False
    try:
        return user["role"] == "admin" or int(user["tg_id"]) in cfg.admin_ids
    except (KeyError, TypeError, ValueError):
        return False


class AccessMiddleware(BaseMiddleware):
    """Registers the user, injects deps and blocks unapproved accounts."""

    def __init__(self, db: Database, cfg: Config, secret: SecretBox, adapters: list) -> None:
        self.db = db
        self.cfg = cfg
        self.secret = secret
        self.adapters = adapters

    async def __call__(self, handler, event: TelegramObject, data: dict[str, Any]):
        tg_user = data.get("event_from_user")
        if tg_user is None:
            return await handler(event, data)

        is_admin = tg_user.id in self.cfg.admin_ids
        user = await self.db.upsert_user(
            tg_user.id, tg_user.username or "", tg_user.first_name or "", is_admin_cfg=is_admin
        )
        data["db"] = self.db
        data["cfg"] = self.cfg
        data["secret"] = self.secret
        data["adapters"] = self.adapters
        data["user"] = user
        data["is_admin"] = is_admin_row(user, self.cfg)

        approved = data["is_admin"] or user["status"] == "approved"
        if not approved and user["status"] == "banned":
            await self._reject(event, "🚫 Your access was revoked by the admin.")
            return None

        if not approved:
            text = (getattr(event, "text", None) or getattr(event, "caption", None) or "").strip()
            if isinstance(event, Message) and text.split()[0].split("@")[0] in BYPASS_COMMANDS:
                return await handler(event, data)
            if isinstance(event, CallbackQuery):
                if event.data and event.data.startswith("adm:"):
                    await event.answer("Admins only.", show_alert=True)
                    return None
            await self._reject(
                event,
                "⏳ Your account is waiting for admin approval.\n"
                "You will get a message here as soon as it is activated.",
            )
            return None

        return await handler(event, data)

    @staticmethod
    async def _reject(event: TelegramObject, text: str) -> None:
        if isinstance(event, Message):
            await event.answer(text)
        elif isinstance(event, CallbackQuery):
            await event.answer(text, show_alert=True)


async def limits_for(db: Database, cfg: Config, user: Any, is_admin: bool) -> tuple[int, int]:
    if is_admin:
        return 10**9, 10**9
    extracts = user["daily_extracts"]
    sends = user["daily_sends"]
    if extracts is None:
        extracts = await db.get_int("default_daily_extracts")
    if sends is None:
        sends = await db.get_int("default_daily_sends")
    return int(extracts), int(sends)


async def quota_state(db: Database, cfg: Config, user: Any, is_admin: bool) -> dict[str, int]:
    used_extracts, used_sends = await db.get_usage(int(user["tg_id"]))
    max_extracts, max_sends = await limits_for(db, cfg, user, is_admin)
    return {
        "used_extracts": used_extracts,
        "used_sends": used_sends,
        "max_extracts": max_extracts,
        "max_sends": max_sends,
        "left_extracts": max(0, max_extracts - used_extracts),
        "left_sends": max(0, max_sends - used_sends),
    }


async def send_course_txt(bot, chat_id: int, course: Course, cfg: Config) -> None:
    from aiogram.types import FSInputFile

    from app.export.txt import summarize

    path = cfg.tmp_dir / filename_for(course)
    path.write_text(render(course), encoding="utf-8")
    try:
        await bot.send_document(
            chat_id,
            FSInputFile(path, filename=filename_for(course)),
            caption=f"📄 {esc(course.title)}\n{summarize(course)} — every file is its own line.",
        )
    finally:
        path.unlink(missing_ok=True)
