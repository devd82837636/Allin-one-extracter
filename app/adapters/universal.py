"""One adapter that reads any site, including platforms we have never seen.

If a coaching app serves a batch page / JSON the same way a browser consumes it,
this adapter will find the files in it — with or without a saved token/cookie.
"""

from __future__ import annotations

import asyncio
import html as htmllib
import json
import logging
import re
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

from app.adapters.base import AdapterError, BaseAdapter, Ctx
from app.models import Course, Item, kind_from_url
from app.services.deepscan import (
    Hit,
    absolutize,
    find_items_path,
    looks_media_url,
    media_hits,
    pick_title,
    urls_in_text,
)
from app.utils.http import UA, FetchError, get_text
from app.utils.text import short

log = logging.getLogger(__name__)

_ANCHOR_RE = re.compile(r"<a\b[^>]*?href\s*=\s*[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
_IFRAME_RE = re.compile(r"<(?:iframe|frame)\b[^>]*?src\s*=\s*[\"']([^\"']+)[\"']", re.I)
_MEDIA_TAG_RE = re.compile(
    r"<(?:video|source|audio)\b[^>]*?(?:src|data-src|data-url)\s*=\s*[\"']([^\"']+)[\"']", re.I
)
_DATA_SRC_RE = re.compile(r"\bdata-(?:src|url|file|href)\s*=\s*[\"'](https?://[^\"']+)[\"']", re.I)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")

# endpoint shapes that most course platforms use for "give me one batch"
_BATCH_API_TEMPLATES = (
    "/api/batch/{id}",
    "/api/v1/batch/{id}",
    "/api/batches/{id}",
    "/api/v1/batches/{id}",
    "/api/course/{id}",
    "/api/v1/course/{id}",
    "/api/courses/{id}",
    "/api/v1/courses/{id}",
    "/api/v1/courses/{id}/content",
    "/api/batch/{id}/content",
    "/api/v1/batch/{id}/items",
)

_MAX_REQUESTS = 18


def _text_of(fragment: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(_TAG_RE.sub(" ", fragment or ""))).strip()


def _page_title(body: str) -> str:
    match = _TITLE_RE.search(body)
    return short(_text_of(match.group(1)), 110) if match else ""


def _batch_id(url: str) -> str:
    parsed = urlparse(url)
    tail = parsed.path.rstrip("/").split("/")[-1]
    if tail and not tail.lower().endswith((".html", ".php", ".aspx", ".htm")):
        return tail
    return ""


class AutoAdapter(BaseAdapter):
    """Reads a link the way a browser does and keeps every video / PDF it finds."""

    id = "auto"
    name = "Auto (any site, no setup)"
    requires_auth = False
    description = (
        "Reads any batch page: HTML, embedded JSON, XHR endpoints, player pages, and the "
        "usual /api/batch/<id> shapes. Uses a saved token/cookie when you have one."
    )

    def matches(self, url: str) -> bool:
        return url.startswith("http")

    async def extract(self, url: str, creds: Optional[dict[str, Any]], ctx: Ctx) -> Course:
        headers = self.headers_from_creds(creds)
        cookies = self.cookies_from_creds(creds)
        origin = f"{urlparse(url).scheme}://{urlparse(url).netloc}"
        headers.setdefault("User-Agent", UA)
        headers.setdefault("Accept", "text/html,application/json;q=0.9,*/*;q=0.8")
        headers.setdefault("Referer", origin + "/")

        try:
            body, final_url = await get_text(ctx.session, url, headers=headers, cookies=cookies or None)
        except FetchError as exc:
            raise AdapterError(f"could not open that link ({exc})") from exc

        title = _page_title(body) or short(urlparse(final_url).path.rsplit("/", 1)[-1] or "batch", 90)
        collector = _Collector(ctx.cfg.max_items_per_batch)
        collector.absorb_page(body, final_url, title)

        endpoints = self._endpoint_candidates(body, final_url, url)
        pages_to_follow = self._follow_targets(body, final_url)

        await self._fan_out(endpoints, pages_to_follow, collector, headers, cookies, ctx, final_url)

        items = collector.items()
        if not items:
            raise AdapterError(
                "I opened that page but found no video or PDF in it. If the batch only shows up "
                "after logging in, send /login <site> <user> <pass> (or /token), and if the app is "
                "an API-only app, use /learn <site> with one cURL copied from it."
            )

        return Course(title=title, source=url, adapter=self.id, items=items)

    # ------------------------------------------------------------------ crawl
    async def _fan_out(
        self,
        endpoints: list[str],
        pages: list[str],
        collector: "_Collector",
        headers: dict[str, str],
        cookies: dict[str, str],
        ctx: Ctx,
        base: str,
    ) -> None:
        sem = asyncio.Semaphore(4)
        budget = {"left": _MAX_REQUESTS}

        async def fetch(target: str, is_page: bool) -> None:
            if budget["left"] <= 0:
                return
            budget["left"] -= 1
            async with sem:
                try:
                    body, final = await get_text(ctx.session, target, headers=headers, cookies=cookies or None)
                except (FetchError, asyncio.TimeoutError, OSError):
                    return
                if is_page:
                    collector.absorb_page(body, final, "")
                else:
                    collector.absorb_payload(body, target)

        tasks = [fetch(ep, False) for ep in endpoints]
        tasks += [fetch(pg, True) for pg in pages if collector.count < 3]
        if tasks:
            await asyncio.gather(*tasks)

        # still thin? follow the player links we found (m3u8 often hides there)
        if collector.count < 3:
            more = [u for u in collector.page_links if u not in pages][:6]
            if more:
                await asyncio.gather(*[fetch(u, True) for u in more])

    def _endpoint_candidates(self, body: str, final_url: str, original: str) -> list[str]:
        origin = f"{urlparse(final_url).scheme}://{urlparse(final_url).netloc}"
        out: list[str] = []
        seen: set[str] = set()

        for raw in urls_in_text(body):
            url = raw
            if not url.startswith("http"):
                continue
            low = url.lower()
            if not any(mark in low for mark in ("/api/", ".json", "graphql", "/v1/", "/v2/")):
                continue
            if urlparse(url).netloc != urlparse(final_url).netloc:
                continue
            if url not in seen:
                seen.add(url)
                out.append(url)

        batch = _batch_id(original) or _batch_id(final_url)
        if batch and len(out) < 8:
            for template in _BATCH_API_TEMPLATES:
                url = origin + template.format(id=batch)
                if url not in seen:
                    seen.add(url)
                    out.append(url)
        return out[:12]

    def _follow_targets(self, body: str, final_url: str) -> list[str]:
        host = urlparse(final_url).netloc
        out: list[str] = []
        seen: set[str] = set()
        for match in _IFRAME_RE.finditer(body):
            url = absolutize(match.group(1), final_url)
            if url and urlparse(url).netloc == host and url not in seen:
                seen.add(url)
                out.append(url)
        for href, label in _ANCHOR_RE.findall(body):
            url = absolutize(href, final_url)
            if not url or urlparse(url).netloc != host or url in seen:
                continue
            text = _text_of(label).lower()
            if any(w in text for w in ("video", "lecture", "lesson", "class", "watch", "play", "pdf", "notes")):
                seen.add(url)
                out.append(url)
            elif any(w in url.lower() for w in ("/video/", "/watch/", "/lesson/", "/player/")):
                seen.add(url)
                out.append(url)
        return out[:10]


class _Collector:
    """Keeps found files in page order, de-duplicated, with a usable title."""

    def __init__(self, limit: int) -> None:
        self.limit = max(1, limit)
        self._items: list[Item] = []
        self._seen: set[str] = set()
        self.page_links: list[str] = []

    @property
    def count(self) -> int:
        return len(self._items)

    def items(self) -> list[Item]:
        """Files in the order they appeared on the page, renumbered 1..n."""
        for idx, item in enumerate(self._items, start=1):
            item.number = idx
        return list(self._items)

    def add(self, url: str, title: str = "", kind: str = "") -> None:
        if len(self._items) >= self.limit:
            return
        url = (url or "").strip()
        if not url.startswith(("http://", "https://")):
            return
        if url in self._seen:
            return
        self._seen.add(url)
        final_kind = kind or kind_from_url(url)
        self._items.append(
            Item(
                title=short(title or _title_from_url(url), 110),
                url=url,
                kind=final_kind,
                number=len(self._items) + 1,
            )
        )

    # ------------------------------------------------------------------
    def absorb_page(self, body: str, final_url: str, title: str) -> None:
        for href, label in _ANCHOR_RE.findall(body):
            url = absolutize(href, final_url)
            if not url:
                continue
            if looks_media_url(url) or kind_from_url(url) in {"video", "pdf"}:
                self.add(url, _text_of(label) or title)
            elif urlparse(url).netloc == urlparse(final_url).netloc:
                self.page_links.append(url)

        for match in _MEDIA_TAG_RE.finditer(body):
            url = absolutize(match.group(1), final_url)
            if url:
                self.add(url, title)

        for match in _DATA_SRC_RE.finditer(body):
            url = absolutize(match.group(1), final_url)
            if url:
                self.add(url, title)

        for raw in urls_in_text(body):
            if looks_media_url(raw):
                self.add(htmllib.unescape(raw), title)

        for blob in _iter_json(body):
            self.absorb_payload(blob, final_url, fallback_title=title)

    def absorb_payload(self, payload: Any, base_url: str, fallback_title: str = "") -> None:
        if isinstance(payload, str):
            text = payload.strip()
            if not text:
                return
            try:
                payload = json.loads(text)
            except (json.JSONDecodeError, ValueError):
                urls = urls_in_text(text)
                for raw in urls:
                    if looks_media_url(raw):
                        self.add(absolutize(raw, base_url), fallback_title)
                return

        items_path = find_items_path(payload) if isinstance(payload, (dict, list)) else ""
        page_title = ""
        if isinstance(payload, dict):
            for key in ("title", "name", "batch_name", "course_name", "heading"):
                val = payload.get(key)
                if isinstance(val, str) and val.strip() and not val.startswith("http"):
                    page_title = val.strip()
                    break
            if not page_title:
                page_title = pick_title(payload, "")

        for hit in media_hits(payload):
            url = absolutize(hit.url, base_url)
            if not url:
                continue
            title = hit.title or page_title or fallback_title
            if items_path and hit.path.startswith(items_path + "."):
                title = hit.title or page_title
            self.add(url, title, hit.kind)


def _iter_json(body: str):
    from app.services.deepscan import extract_json_blobs

    yield from extract_json_blobs(body)


def _title_from_url(url: str) -> str:
    tail = urlparse(url).path.rstrip("/").split("/")[-1]
    tail = re.sub(r"%[0-9A-Fa-f]{2}", " ", tail)
    stem, dot, ext = tail.rpartition(".")
    if dot and 0 < len(ext) <= 5:
        tail = stem
    tail = re.sub(r"[_\-]+", " ", tail)
    return short(tail.strip() or "file", 90)
