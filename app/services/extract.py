from __future__ import annotations

import logging
from typing import Any, Optional

from app.adapters import adapter_by_id, get_adapter
from app.adapters.base import AdapterError, BaseAdapter, Ctx
from app.models import Course, Item

log = logging.getLogger(__name__)


class ExtractResult:
    def __init__(self, course: Course, adapter: BaseAdapter) -> None:
        self.course = course
        self.adapter = adapter


async def do_extract(
    adapters: list[BaseAdapter],
    ctx: Ctx,
    url: str,
    creds: Optional[dict[str, Any]] = None,
    adapter_id: Optional[str] = None,
) -> ExtractResult:
    adapter = adapter_by_id(adapters, adapter_id) if adapter_id else None
    adapter = adapter or get_adapter(url, adapters)
    if adapter is None:
        raise AdapterError("no adapter can handle that link")

    course = await adapter.extract(url, creds, ctx)

    # normalize: absolute http links only, de-duplicated, capped
    clean: list[Item] = []
    seen: set[str] = set()
    for item in course.items:
        if not item.url or not item.url.startswith(("http://", "https://")):
            continue
        if item.url in seen:
            continue
        seen.add(item.url)
        item.number = len(clean) + 1
        clean.append(item)
        if len(clean) >= ctx.cfg.max_items_per_batch:
            break

    if not clean:
        raise AdapterError("that batch came back empty — nothing downloadable in it")

    course.items = clean
    return ExtractResult(course, adapter)
