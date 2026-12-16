from __future__ import annotations

import logging
from pathlib import Path

import aiohttp

from app.config import Config
from app.models import Item, VIDEO
from app.utils.http import FetchError, TooLarge, download, hls_to_mp4

log = logging.getLogger(__name__)

HLS_SUFFIXES = (".m3u8", ".mpd")


class TooBig(FetchError):
    pass


async def materialize(
    session: aiohttp.ClientSession,
    item: Item,
    work_dir: Path,
    *,
    cfg: Config,
    headers: dict[str, str] | None = None,
    max_bytes: int | None = None,
) -> Path:
    """Download one item to work_dir (HLS playlists get remuxed into mp4)."""
    limit = max_bytes or cfg.max_upload_bytes
    work_dir.mkdir(parents=True, exist_ok=True)

    bare = item.url.split("?")[0].lower()
    try:
        if bare.endswith(HLS_SUFFIXES):
            return await hls_to_mp4(
                item.url,
                work_dir,
                ffmpeg_bin=cfg.ffmpeg_bin,
                headers=headers or None,
                name_hint=item.title or "video",
            )
        return await download(
            session,
            item.url,
            work_dir,
            headers=headers or None,
            max_bytes=limit,
            fallback_name=item.title or "file",
        )
    except TooLarge as exc:
        raise TooBig(str(exc)) from exc


def looks_like_video(path: Path, item: Item) -> bool:
    return item.kind == VIDEO or path.suffix.lower() in {".mp4", ".webm", ".mov", ".mkv", ".m4v"}
