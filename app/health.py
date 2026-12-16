from __future__ import annotations

"""Tiny HTTP health endpoint.

Render (and most PaaS) require a web service to bind a port and answer HTTP
checks, otherwise the deploy is marked as failed / the instance is killed.
The bot itself still talks to Telegram over long polling; this server exists
only so the platform sees a healthy port.
"""

import logging

from aiohttp import web

log = logging.getLogger("batchx.health")


async def _health(_: web.Request) -> web.Response:
    return web.json_response({"status": "ok", "service": "batchx-bot"})


async def start_health_server(port: int) -> web.AppRunner:
    """Bind 0.0.0.0:$PORT and return the runner so it can be cleaned up."""
    app = web.Application()
    app.router.add_get("/", _health)
    app.router.add_get("/health", _health)
    app.router.add_get("/healthz", _health)

    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=port)
    await site.start()
    log.info("health server listening on 0.0.0.0:%s", port)
    return runner
