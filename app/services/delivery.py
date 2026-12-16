from __future__ import annotations

import asyncio
import logging
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Optional

import aiohttp
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramEntityTooLarge
from aiogram.types import FSInputFile, Message

from app.config import Config
from app.models import Course, Item
from app.services.fetch import TooBig, looks_like_video, materialize
from app.utils.http import FetchError
from app.utils.text import esc, human_size, safe_name, short

log = logging.getLogger(__name__)

_CANCEL: dict[int, bool] = {}


def request_cancel(chat_id: int) -> None:
    _CANCEL[chat_id] = True


def is_cancelled(chat_id: int) -> bool:
    return _CANCEL.get(chat_id, False)


def clear_cancel(chat_id: int) -> None:
    _CANCEL.pop(chat_id, None)


@dataclass
class DeliveryStats:
    sent: int = 0
    skipped: int = 0
    failed: int = 0
    stopped: bool = False
    errors: list[str] = field(default_factory=list)

    def note_error(self, text: str) -> None:
        self.errors.append(short(text, 120))
        self.errors = self.errors[-6:]


def _caption(item: Item, index: int, total: int) -> str:
    head = f"{index}/{total} · {esc(item.title)}"
    if len(head) > 950:
        head = head[:940] + "…"
    return head


async def send_one(
    bot: Bot,
    chat_id: int,
    path: Path,
    item: Item,
    index: int,
    total: int,
) -> None:
    caption = _caption(item, index, total)
    if looks_like_video(path, item):
        try:
            await bot.send_chat_action(chat_id, "upload_video")
            await bot.send_video(
                chat_id,
                FSInputFile(path, filename=path.name),
                caption=caption,
                supports_streaming=True,
            )
            return
        except TelegramBadRequest as exc:
            log.info("send_video failed (%s), falling back to document", exc)
        except TelegramEntityTooLarge:
            raise
    await bot.send_chat_action(chat_id, "upload_document")
    await bot.send_document(chat_id, FSInputFile(path, filename=path.name), caption=caption)


async def deliver_series(
    bot: Bot,
    chat_id: int,
    course: Course,
    cfg: Config,
    session: aiohttp.ClientSession,
    *,
    headers: Optional[dict[str, str]] = None,
    start_index: int = 0,
    status: Optional[Message] = None,
    max_bytes: Optional[int] = None,
    delay: Optional[float] = None,
    job_id: Optional[int] = None,
    on_sent: Optional[Callable[[int], Awaitable[None]]] = None,
    persist: Optional[Callable[[int], Awaitable[None]]] = None,
) -> DeliveryStats:
    """Send every item of a course one by one, in order."""
    stats = DeliveryStats()
    total = len(course.items)
    limit = max_bytes or cfg.max_upload_bytes
    pause = cfg.send_delay if delay is None else delay
    work_dir = cfg.tmp_dir / f"series-{chat_id}-{int(time.time())}-{job_id or 0}"
    work_dir.mkdir(parents=True, exist_ok=True)
    clear_cancel(chat_id)

    try:
        for offset, item in enumerate(course.items[start_index:], start=start_index):
            index = offset + 1
            if is_cancelled(chat_id):
                stats.stopped = True
                break

            if status is not None and (index == 1 or index % 5 == 0 or index == total):
                try:
                    await status.edit_text(
                        f"📤 Sending {index}/{total}\n"
                        f"<i>{esc(short(item.title, 60))}</i>"
                    )
                except TelegramBadRequest:
                    pass

            path: Optional[Path] = None
            try:
                path = await materialize(
                    session, item, work_dir, cfg=cfg, headers=headers, max_bytes=limit
                )
                await send_one(bot, chat_id, path, item, index, total)
                stats.sent += 1
                if on_sent:
                    await on_sent(1)
                if persist:
                    await persist(index)
            except TooBig:
                stats.skipped += 1
                stats.note_error(f"{short(item.title, 40)}: bigger than {human_size(limit)}")
                await bot.send_message(
                    chat_id,
                    f"⚠️ {esc(short(item.title, 60))}\n"
                    f"File is over the {cfg.max_upload_mb} MB upload limit — link kept in the txt:\n"
                    f"{item.url}",
                )
            except (FetchError, asyncio.TimeoutError, OSError) as exc:
                stats.failed += 1
                stats.note_error(f"{short(item.title, 40)}: {exc}")
                log.warning("item failed: %s (%s)", item.url, exc)
            except TelegramEntityTooLarge:
                stats.skipped += 1
                stats.note_error(f"{short(item.title, 40)}: telegram refused the size")
            except Exception as exc:  # never let one bad item kill the series
                stats.failed += 1
                stats.note_error(f"{short(item.title, 40)}: {type(exc).__name__}")
                log.exception("unexpected item error")
            finally:
                if path and path.exists():
                    try:
                        path.unlink()
                    except OSError:
                        pass

            if pause and index < total:
                await asyncio.sleep(pause)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
        clear_cancel(chat_id)

    return stats


def safe_work_dir(cfg: Config, name: str) -> Path:
    d = cfg.tmp_dir / safe_name(name, "run", 40)
    d.mkdir(parents=True, exist_ok=True)
    return d
