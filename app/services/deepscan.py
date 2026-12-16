"""Generic media harvesting from arbitrary JSON / HTML.

Nothing in here knows anything about KGS, PE or APPX. It walks whatever a site
returns and picks out every string that is a video or a document, together with
the title of the object it sat in. That is what lets the bot read platforms it
has never seen before.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Iterator
from urllib.parse import urljoin, urlparse

VIDEO_EXT = (".mp4", ".m3u8", ".mpd", ".webm", ".mkv", ".mov", ".ts", ".m4v", ".flv")
DOC_EXT = (".pdf", ".zip", ".rar", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx")
AUDIO_EXT = (".m4a", ".mp3", ".aac", ".wav")
MEDIA_EXT = VIDEO_EXT + DOC_EXT + AUDIO_EXT

# keys whose value is almost always a real file even without an extension
STRONG_KEYS = {
    "video", "video_url", "videourl", "videoUrl", "video_link", "videolink", "vurl",
    "mp4", "mp4_url", "hls", "hls_url", "hlsurl", "m3u8", "m3u8_url",
    "play_url", "playurl", "player_url", "stream", "stream_url", "streamurl",
    "file", "file_url", "fileurl", "fileUrl", "files", "download", "download_url",
    "downloadurl", "downloadUrl", "attachment", "attachments", "pdf", "pdf_url",
    "pdfurl", "pdfUrl", "notes", "notes_url", "notesurl", "notesUrl",
    "content_url", "media", "media_url", "mediaurl", "src_url",
}

# weak keys are only accepted when the value really looks like a file
WEAK_KEYS = {"url", "src", "link", "path", "href", "location", "address", "source"}

TITLE_KEYS = (
    "title", "name", "topic", "lesson_name", "lessonName", "lecture_name",
    "chapter_name", "chapterName", "chapter", "subject_name", "subjectName",
    "subject", "heading", "label", "file_name", "filename", "display_name",
)

_OPEN_URL = re.compile(r"https?://[^\s\"'<>\\\\)\]}]+", re.I)
_EXT_RE = re.compile(r"\.([a-z0-9]{2,5})(?:$|[?#])", re.I)


@dataclass
class Hit:
    url: str
    title: str = ""
    path: str = ""      # dotted path inside the JSON, list indices skipped
    key: str = ""
    kind: str = ""

    def as_tuple(self) -> tuple[str, str]:
        return self.url, self.title


def strip_ext(url: str) -> str:
    return re.sub(r"[?#].*$", "", url or "").lower()


def ext_kind(url: str) -> str:
    path = strip_ext(url)
    if path.endswith(VIDEO_EXT):
        return "video"
    if path.endswith(DOC_EXT):
        return "pdf" if path.endswith(".pdf") else "other"
    if path.endswith(AUDIO_EXT):
        return "other"
    return ""


def looks_media_url(url: str) -> bool:
    """True for real file URLs, including query-only HLS endpoints."""
    if not url or not url.lower().startswith(("http://", "https://")):
        return False
    path = strip_ext(url)
    if path.endswith(MEDIA_EXT):
        return True
    low = url.lower()
    markers = ("/hls/", "/mp4/", "/videos/", "/video/", "/pdf/", "/files/", "/media/",
               "/download/", "/attachments/", "format=m3u8", ".m3u8?", "type=m3u8",
               "playlist.m3u8", "/stream/")
    return any(m in low for m in markers)


def _looks_like_file_value(url: str) -> bool:
    if not url or not url.lower().startswith(("http://", "https://")):
        return False
    if looks_media_url(url):
        return True
    return bool(_EXT_RE.search(strip_ext(url)))


def pick_title(node: dict[str, Any], fallback: str = "") -> str:
    for key in TITLE_KEYS:
        val = node.get(key)
        if isinstance(val, str) and val.strip() and not val.strip().lower().startswith("http"):
            return val.strip()[:110]
        if isinstance(val, (int, float)):
            return str(val)
    return fallback


def _stringify(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def media_hits(payload: Any, *, max_hits: int = 4000, max_depth: int = 12) -> list[Hit]:
    """Walk any JSON value and return every file URL inside it."""
    hits: list[Hit] = []

    def walk(node: Any, trail: list[str], label: str, depth: int) -> None:
        if depth > max_depth or len(hits) >= max_hits:
            return
        if isinstance(node, dict):
            local = pick_title(node) or label
            kind_hint = str(node.get("type") or node.get("file_type") or node.get("fileType") or "").lower()
            for key, val in node.items():
                step = trail + [str(key)]
                if isinstance(val, str):
                    if _accept(key, val, node, kind_hint):
                        hits.append(
                            Hit(
                                url=val.strip(),
                                title=local,
                                path=".".join(step),
                                key=str(key),
                                kind=ext_kind(val) or ("pdf" if "pdf" in kind_hint else ("video" if "video" in kind_hint else "")),
                            )
                        )
                elif isinstance(val, (dict, list)):
                    walk(val, step, local, depth + 1)
        elif isinstance(node, list):
            for val in node:
                walk(val, trail, label, depth + 1)

    walk(payload, [], "", 0)
    return hits


def _accept(key: str, value: str, parent: dict[str, Any], kind_hint: str) -> bool:
    if not value or len(value) > 4000:
        return False
    if value.lower().startswith(("javascript:", "mailto:", "data:", "#")):
        return False
    low_key = str(key)
    if low_key in STRONG_KEYS:
        if not value.lower().startswith(("http://", "https://", "/")):
            return False
        # these key names are specific enough: CDN links often carry no extension
        return True
    if low_key in WEAK_KEYS:
        return looks_media_url(value) or bool(_EXT_RE.search(strip_ext(value)))
    # unknown key: only very obviously a media URL (m3u8/mp4/pdf...)
    return looks_media_url(value) and bool(_EXT_RE.search(strip_ext(value)))


def find_items_path(payload: Any, *, max_depth: int = 10) -> str:
    """Find the dotted path of the list that holds the actual items."""
    best_score = 0
    best_path = ""

    def score_list(items: list[Any]) -> int:
        dicts = [x for x in items if isinstance(x, dict)]
        if not dicts:
            return 0
        total = 0
        for entry in dicts[:60]:
            total += len(media_hits(entry, max_hits=20, max_depth=5))
        # prefer lists where most entries carry a file
        return total if total >= max(1, len(dicts) // 2) else 0

    def walk(node: Any, trail: list[str], depth: int) -> None:
        nonlocal best_score, best_path
        if depth > max_depth:
            return
        if isinstance(node, dict):
            for key, val in node.items():
                walk(val, trail + [str(key)], depth + 1)
        elif isinstance(node, list):
            got = score_list(node)
            if got > best_score:
                best_score, best_path = got, ".".join(trail)
            for val in node:
                walk(val, trail, depth + 1)

    walk(payload, [], 0)
    return best_path


def extract_json_blobs(text: str) -> Iterator[Any]:
    """Pull every parseable JSON object/array out of an HTML or JS document."""
    if not text:
        return
    stripped = text.strip()
    if stripped.startswith(("{", "[")):
        try:
            yield json.loads(stripped)
        except json.JSONDecodeError:
            pass

    # <script type="application/json"> blocks and inline assignments
    for match in re.finditer(r"<script[^>]*>(.*?)</script>", text, re.I | re.S):
        chunk = match.group(1).strip()
        if not chunk:
            continue
        if chunk[0] in "{[":
            try:
                yield json.loads(chunk)
                continue
            except json.JSONDecodeError:
                pass
        eq = chunk.find("=")
        if 0 < eq < 120:
            right = chunk[eq + 1:].strip().rstrip(";")
            if right[:1] in "{[":
                try:
                    yield json.loads(right)
                    continue
                except json.JSONDecodeError:
                    pass
        # last resort: the biggest {...} inside the script
        for blob in re.finditer(r"\{[\s\S]{40,200000}?\}\s*;?\s*$", chunk):
            try:
                yield json.loads(blob.group(0).rstrip(";").strip())
            except json.JSONDecodeError:
                continue


def urls_in_text(text: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in _OPEN_URL.findall(text or ""):
        url = raw.rstrip(".,;:'\"")
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def absolutize(url: str, base: str) -> str:
    url = (url or "").strip()
    if not url or url.startswith(("javascript:", "mailto:", "data:", "#")):
        return ""
    if url.startswith("//"):
        return "https:" + url
    if not url.startswith("http"):
        return urljoin(base, url)
    return url
