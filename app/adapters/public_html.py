from __future__ import annotations

import html as htmllib
import json
import re
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

from app.adapters.base import AdapterError, BaseAdapter, Ctx
from app.models import Course, Item, kind_from_url
from app.utils.http import FetchError, get_text
from app.utils.text import short

VIDEO_EXT = (".mp4", ".m3u8", ".mpd", ".webm", ".mkv", ".mov", ".ts")
DOC_EXT = (".pdf",)

_ANCHOR_RE = re.compile(r"<a\b[^>]*?href\s*=\s*[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
_RAW_URL_RE = re.compile(r"https?://[^\s\"'<>\\\\)\]]+", re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def _clean(text: str) -> str:
    text = _TAG_RE.sub(" ", text or "")
    text = htmllib.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _is_media(url: str) -> bool:
    path = re.sub(r"[?#].*$", "", url).lower()
    return path.endswith(VIDEO_EXT) or path.endswith(DOC_EXT)


def _derive_title(url: str) -> str:
    tail = urlparse(url).path.rstrip("/").split("/")[-1]
    tail = re.sub(r"%[0-9A-Fa-f]{2}", " ", tail)
    tail = re.sub(r"[_\-]+", " ", tail)
    return short(tail.strip() or "untitled", 90)


class PublicHtmlAdapter(BaseAdapter):
    """No-login adapter: reads any public page and pulls every video / pdf link out of it.

    Handles three common public shapes:
      1. plain HTML with <a href="...mp4|pdf">
      2. pages that keep the real links inside <script> / JSON blobs
      3. batch pages that render a list of player links (m3u8/mpd)
    """

    id = "public"
    name = "Public page (no login)"
    requires_auth = False
    description = "Paste a public batch/page link; the bot scrapes every video and PDF link it can see."

    def matches(self, url: str) -> bool:
        return url.startswith("http")

    async def extract(self, url: str, creds: Optional[dict[str, Any]], ctx: Ctx) -> Course:
        headers = self.headers_from_creds(creds)
        cookies = self.cookies_from_creds(creds)
        try:
            body, final_url = await get_text(ctx.session, url, headers=headers or None, cookies=cookies or None)
        except FetchError as exc:
            raise AdapterError(f"could not open that link ({exc})") from exc

        title = ""
        match = _TITLE_RE.search(body)
        if match:
            title = _clean(match.group(1))[:120]

        found: list[tuple[str, str]] = []          # (title, absolute url)
        seen: set[str] = set()

        for href, label in _ANCHOR_RE.findall(body):
            absolute = self._abs(href, final_url)
            if absolute and _is_media(absolute) and absolute not in seen:
                seen.add(absolute)
                found.append((_clean(label) or _derive_title(absolute), absolute))

        for raw in _RAW_URL_RE.findall(body):
            candidate = raw.rstrip(".,;\"'")
            if candidate.startswith(("http://", "https://")) and _is_media(candidate) and candidate not in seen:
                seen.add(candidate)
                found.append((_derive_title(candidate), candidate))

        # JSON-shaped sources: {"title": "...", "url|file|link": "..."}
        for blob in re.findall(r"\{[^{}]*(?:\"[^\"]*\"\s*:\s*\"[^\"]*\")[^{}]*\}", body):
            if len(blob) > 2000:
                continue
            try:
                obj = json.loads(blob)
            except json.JSONDecodeError:
                continue
            link = self._deep_link(obj)
            if link and link not in seen and _is_media(link):
                seen.add(link)
                label = str(obj.get("title") or obj.get("name") or obj.get("topic") or "") or _derive_title(link)
                found.append((short(label, 90), self._abs(link, final_url)))

        if not found:
            raise AdapterError(
                "no video or PDF links found on that page. "
                "It is probably a login-only batch — add a recipe with login/token for this coaching."
            )

        items: list[Item] = []
        for idx, (label, link) in enumerate(found[: ctx.cfg.max_items_per_batch], start=1):
            items.append(Item(title=label, url=link, kind=kind_from_url(link), number=idx))

        return Course(
            title=title or short(_derive_title(final_url), 90),
            source=url,
            adapter=self.id,
            items=items,
        )

    # ------------------------------------------------------------------
    @staticmethod
    def _abs(link: str, base: str) -> str:
        link = (link or "").strip()
        if not link or link.startswith(("javascript:", "mailto:", "data:", "#")):
            return ""
        if link.startswith("//"):
            return "https:" + link
        if not link.startswith("http"):
            return urljoin(base, link)
        return link

    @classmethod
    def _deep_link(cls, obj: Any, depth: int = 0) -> str:
        if depth > 4:
            return ""
        if isinstance(obj, dict):
            for key in ("url", "file", "link", "src", "video_url", "pdf_url", "download_url", "hls"):
                val = obj.get(key)
                if isinstance(val, str) and val.startswith("http"):
                    return val
            for val in obj.values():
                got = cls._deep_link(val, depth + 1)
                if got:
                    return got
        elif isinstance(obj, list):
            for val in obj:
                got = cls._deep_link(val, depth + 1)
                if got:
                    return got
        return ""
