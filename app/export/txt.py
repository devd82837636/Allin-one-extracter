from __future__ import annotations

import re

from app.models import Course, Item, PDF, VIDEO, kind_from_url
from app.utils.text import safe_name, short

MAGIC = "#BATCHX 1"

_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)
_TAGS_RE = re.compile(r"\[([^\]]*)\]")


def _clean_field(text: str) -> str:
    """Keep one item per line and never let a title fake a [TAG] header."""
    text = re.sub(r"[\r\n\t]+", " ", str(text or ""))
    text = text.replace("[", "(").replace("]", ")").replace("#", "№")
    return re.sub(r"\s{2,}", " ", text).strip()


def render(course: Course) -> str:
    """Course -> the txt file the bot sends back and can re-read later."""
    lines: list[str] = [MAGIC]
    lines.append(f"#title: {_clean_field(course.title)}")
    lines.append(f"#adapter: {_clean_field(course.adapter)}")
    lines.append(f"#source: {course.source}")
    lines.append(f"#created: {course.created}")
    lines.append(f"#count: {len(course.items)}")
    video_count = sum(1 for i in course.items if i.kind == VIDEO)
    pdf_count = sum(1 for i in course.items if i.kind == PDF)
    lines.append(f"#videos: {video_count}")
    lines.append(f"#pdfs: {pdf_count}")
    lines.append("#---")
    lines.append("")

    for idx, item in enumerate(course.items, start=1):
        tags = [item.kind.upper() if item.kind in (VIDEO, PDF) else "FILE", f"{idx:03d}"]
        if item.section:
            tags.append(_clean_field(item.section))
        if item.chapter:
            tags.append(_clean_field(item.chapter))
        title = _clean_field(item.title) or f"item {idx}"
        lines.append("".join(f"[{t}]" for t in tags) + " " + title)
        lines.append(item.url)
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def filename_for(course: Course) -> str:
    return f"{safe_name(course.title, 'batch', 60)}__{course.adapter}.txt"


def title_from_url(url: str) -> str:
    tail = re.sub(r"[?#].*$", "", url).rstrip("/").split("/")[-1]
    tail = re.sub(r"%[0-9A-Fa-f]{2}", " ", tail)
    stem, dot, ext = tail.rpartition(".")
    if dot and 0 < len(ext) <= 5:
        tail = stem
    tail = re.sub(r"[_\-]+", " ", tail)
    return short(tail.strip() or "file", 90)


def parse(text: str) -> Course:
    """txt -> Course.

    Understands the export above and also hand made lists:
        Physics L1
        https://example.com/l1.mp4
        https://example.com/notes.pdf
    """
    title = ""
    adapter = "txt"
    source = ""
    created = ""
    items: list[Item] = []
    seen: set[str] = set()

    pending_title = ""
    pending_kind = ""
    pending_section = ""
    pending_chapter = ""

    def reset() -> None:
        nonlocal pending_title, pending_kind, pending_section, pending_chapter
        pending_title = ""
        pending_kind = ""
        pending_section = ""
        pending_chapter = ""

    def add(url: str) -> None:
        if not url or url in seen:
            reset()
            return
        seen.add(url)
        kind = pending_kind if pending_kind in (VIDEO, PDF) else kind_from_url(url)
        items.append(
            Item(
                title=pending_title or title_from_url(url),
                url=url,
                kind=kind,
                section=pending_section,
                chapter=pending_chapter,
                number=len(items) + 1,
            )
        )
        reset()

    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue

        if line.startswith("#"):
            body = line[1:]
            if ":" in body:
                key, val = body.split(":", 1)
                key, val = key.strip().lower(), val.strip()
                if key == "title":
                    title = val
                elif key == "adapter":
                    adapter = val or adapter
                elif key == "source":
                    source = val
                elif key == "created":
                    created = val
            continue

        if line.startswith("[") and "]" in line:
            tags = [t.strip() for t in _TAGS_RE.findall(line)]
            rest = line[line.rfind("]") + 1:].strip()
            pending_kind = tags[0].lower() if tags else ""
            pending_section = tags[2] if len(tags) > 2 else ""
            pending_chapter = tags[3] if len(tags) > 3 else ""
            pending_title = rest
            url_match = _URL_RE.search(rest)
            if url_match:
                url = url_match.group(0).rstrip(").,;'\"")
                pending_title = rest[: url_match.start()].strip()
                add(url)
            continue

        url_match = _URL_RE.search(line)
        if url_match:
            url = url_match.group(0).rstrip(").,;'\"")
            if not pending_title:
                prefix = line[: url_match.start()].strip(" -–:|")
                pending_title = prefix
            add(url)
            continue

        pending_title = re.sub(r"^[\d]+[.)\-]\s*", "", line).strip() or line

    if not title:
        first = items[0].title if items else "imported batch"
        title = short(first, 70)

    return Course(title=title, source=source, adapter=adapter, created=created, items=items)


def summarize(course: Course) -> str:
    counts = course.counts()
    parts = [f"{counts[VIDEO]} videos", f"{counts[PDF]} PDFs"]
    if counts.get("other"):
        parts.append(f"{counts['other']} other files")
    return " · ".join(parts)
