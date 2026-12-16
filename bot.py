from __future__ import annotations

import asyncio
import logging
import os
import shutil

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from app.adapters import load_adapters
from app.config import load_config
from app.db import Database
from app.health import start_health_server
from app.handlers import admin as admin_handlers
from app.handlers import user as user_handlers
from app.handlers.common import AccessMiddleware
from app.utils.crypto import SecretBox

log = logging.getLogger("batchx")


async def main() -> None:
    cfg = load_config()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log.info("starting BatchX")

    # temp files never survive a restart
    shutil.rmtree(cfg.tmp_dir, ignore_errors=True)
    cfg.tmp_dir.mkdir(parents=True, exist_ok=True)

    db = Database(cfg.db_path)
    await db.connect(
        {
            "require_approval": str(cfg.require_approval).lower(),
            "public_mode": str(cfg.public_mode).lower(),
            "max_upload_mb": str(cfg.max_upload_mb),
            "default_daily_extracts": str(cfg.default_daily_extracts),
            "default_daily_sends": str(cfg.default_daily_sends),
        }
    )
    secret = SecretBox(cfg.data_dir / "secret.key")
    adapters = load_adapters(cfg)
    log.info("adapters: %s", ", ".join(a.id for a in adapters))

    bot = Bot(token=cfg.token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())

    middleware = AccessMiddleware(db, cfg, secret, adapters)
    dp.message.middleware(middleware)
    dp.callback_query.middleware(middleware)

    dp.include_router(admin_handlers.router)
    dp.include_router(user_handlers.router)

    await bot.set_my_commands(
        [
            BotCommand(command="start", description="How BatchX works"),
            BotCommand(command="account", description="Limits and usage"),
            BotCommand(command="help", description="Full command list"),
            BotCommand(command="stop", description="Stop a running series"),
            BotCommand(command="resume", description="Continue the last series"),
            BotCommand(command="admin", description="Admin panel"),
        ]
    )
    await bot.delete_webhook(drop_pending_updates=cfg.drop_pending_updates)

    # PaaS hosts (Render, Railway, Koyeb...) inject PORT and expect an open HTTP port.
    # Locally PORT is unset, so nothing extra runs.
    health_runner = None
    port_raw = (os.getenv("PORT") or "").strip()
    if port_raw.isdigit():
        health_runner = await start_health_server(int(port_raw))

    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        if health_runner is not None:
            await health_runner.cleanup()
        await db.close()
        await bot.session.close()
        log.info("stopped")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
