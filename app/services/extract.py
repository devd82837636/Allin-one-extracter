from __future__ import annotations

import logging
from typing import Any, Optional

from app.adapters import adapter_by_id, get_adapter
from app.adapters.base import AdapterError, BaseAdapter, Ctx
from app.models import Course, Item

log = logging.getLogger(__name__)


class ExtractResult:
    def __init__(self, course: Course, adapter: BaseAdapter, fell_back: bool = False) -> None:
        self.course = course
        self.adapter = adapter
        self.fell_back = fell_back


def _clean(course: Course, ctx: Ctx) -> list[Item]:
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
    return clean


async def do_extract(
    adapters: list[BaseAdapter],
    ctx: Ctx,
    url: str,
    creds: Optional[dict[str, Any]] = None,
    adapter_id: Optional[str] = None,
) -> ExtractResult:
    primary = adapter_by_id(adapters, adapter_id) if adapter_id else None
    primary = primary or get_adapter(url, adapters)
    if primary is None:
        raise AdapterError("no adapter can handle that link")

    chain: list[BaseAdapter] = [primary]
    if not adapter_id:
        # a named recipe can be stale or half-filled: try the generic readers too
        for fallback_id in ("auto", "public"):
            extra = adapter_by_id(adapters, fallback_id)
            if extra is not None and extra is not primary:
                chain.append(extra)

    errors: list[str] = []
    for adapter in chain:
        try:
            course = await adapter.extract(url, creds, ctx)
        except AdapterError as exc:
            errors.append(f"{adapter.id}: {exc}")
            continue
        clean = _clean(course, ctx)
        if not clean:
            errors.append(f"{adapter.id}: nothing downloadable found")
            continue
        course.items = clean
        return ExtractResult(course, adapter, fell_back=adapter is not primary)

    detail = errors[0] if errors else "nothing found"
    if len(chain) > 1:
        detail = f"{detail} (also tried {len(chain) - 1} fallback reader)"
    raise AdapterError(detail)
