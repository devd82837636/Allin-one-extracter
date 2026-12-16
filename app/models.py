from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Optional

VIDEO = "video"
PDF = "pdf"
OTHER = "other"

_EXT_KIND = {
    ".mp4": VIDEO,
    ".mkv": VIDEO,
    ".webm": VIDEO,
    ".m3u8": VIDEO,
    ".mpd": VIDEO,
    ".mov": VIDEO,
    ".ts": VIDEO,
    ".pdf": PDF,
    ".zip": OTHER,
    ".rar": OTHER,
    ".doc": OTHER,
    ".docx": OTHER,
    ".png": OTHER,
    ".jpg": OTHER,
}


def kind_from_url(url: str) -> str:
    path = re.sub(r"[?#].*$", "", url or "").lower()
    for ext, kind in _EXT_KIND.items():
        if path.endswith(ext):
            return kind
    return OTHER


@dataclass
class Item:
    title: str
    url: str
    kind: str = ""
    section: str = ""
    chapter: str = ""
    number: Optional[int] = None

    def __post_init__(self) -> None:
        if not self.kind:
            self.kind = kind_from_url(self.url)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Item":
        return cls(
            title=str(raw.get("title") or ""),
            url=str(raw.get("url") or ""),
            kind=str(raw.get("kind") or ""),
            section=str(raw.get("section") or ""),
            chapter=str(raw.get("chapter") or ""),
            number=raw.get("number"),
        )


@dataclass
class Course:
    title: str
    source: str
    adapter: str
    items: list[Item] = field(default_factory=list)
    created: str = ""

    def __post_init__(self) -> None:
        if not self.created:
            self.created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def counts(self) -> dict[str, int]:
        out = {VIDEO: 0, PDF: 0, OTHER: 0}
        for it in self.items:
            out[it.kind if it.kind in out else OTHER] += 1
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "source": self.source,
            "adapter": self.adapter,
            "created": self.created,
            "items": [i.to_dict() for i in self.items],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Course":
        return cls(
            title=str(raw.get("title") or "batch"),
            source=str(raw.get("source") or ""),
            adapter=str(raw.get("adapter") or "unknown"),
            created=str(raw.get("created") or ""),
            items=[Item.from_dict(x) for x in raw.get("items") or []],
        )

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)

    @classmethod
    def from_json(cls, blob: str) -> "Course":
        return cls.from_dict(json.loads(blob))
