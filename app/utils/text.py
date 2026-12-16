from __future__ import annotations

import re
import unicodedata
from typing import Any

_SAFE = re.compile(r"[^A-Za-z0-9._\-\u4e00-\u9fff ]+")


def jget(data: Any, path: str | None, default: Any = None) -> Any:
    """Tiny dot-path getter: 'data.items.0.title', trailing '[]' is ignored."""
    if path in (None, "", "."):
        return data
    cur = data
    for raw in str(path).split("."):
        part = raw.strip()
        if part.endswith("[]"):
            part = part[:-2]
        if not part:
            continue
        if isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return default
        elif isinstance(cur, dict):
            if part not in cur:
                return default
            cur = cur[part]
        else:
            return default
    return cur


def fill(template: Any, values: dict[str, Any]) -> Any:
    """Recursively {place} substitution inside str / dict / list structures."""
    if isinstance(template, str):
        out = template
        for key, val in values.items():
            out = out.replace("{" + key + "}", "" if val is None else str(val))
        return out
    if isinstance(template, dict):
        return {k: fill(v, values) for k, v in template.items()}
    if isinstance(template, list):
        return [fill(v, values) for v in template]
    return template


def human_size(num: int | float) -> str:
    step = 1024.0
    val = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < step or unit == "TB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= step
    return f"{val:.1f} TB"


def safe_name(text: str, fallback: str = "file", max_len: int = 90) -> str:
    text = unicodedata.normalize("NFKC", str(text or "")).strip()
    text = text.replace("/", "_").replace("\\", "_").replace("\n", " ").replace("\r", " ")
    text = _SAFE.sub("_", text)
    text = re.sub(r"\s+", " ", text).strip(" ._")
    if not text:
        text = fallback
    return text[:max_len]


def slug(text: str, fallback: str = "batch", max_len: int = 60) -> str:
    out = safe_name(text, fallback=fallback, max_len=max_len).replace(" ", "_")
    return out or fallback


def esc(text: object) -> str:
    """HTML-escape anything that came from a batch title or an error string."""
    from html import escape

    return escape(str(text or ""), quote=False)


def short(text: str, limit: int = 60) -> str:
    text = (text or "").replace("\n", " ").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def iso_now_utc() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def looks_like_url(text: str) -> bool:
    if not text:
        return False
    text = text.strip()
    return bool(re.match(r"^(https?|ftp)://", text, re.I))
