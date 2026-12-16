from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import aiohttp

from app.config import Config
from app.models import Item, PDF, VIDEO
from app.utils.http import FetchError, TooLarge, download, get_text, hls_to_mp4

log = logging.getLogger(__name__)

HLS_SUFFIXES = (".m3u8", ".mpd")
DRM_MARKERS = ("sample-aes", "widevine", "playready", "skd://", "urn:uuid:edef8ba9")


class TooBig(FetchError):
    pass


class DrmError(FetchError):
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
    """Download one item to work_dir (HLS playlists get remuxed into mp4).

    ``max_bytes`` caps the download itself; it defaults to the (much larger) download
    limit, because anything above the upload limit is split afterwards, not skipped.
    """
    limit = max_bytes or cfg.max_download_bytes
    work_dir.mkdir(parents=True, exist_ok=True)

    bare = item.url.split("?")[0].lower()
    try:
        if bare.endswith(HLS_SUFFIXES):
            await _check_drm(session, item.url, headers)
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


async def _check_drm(
    session: aiohttp.ClientSession,
    url: str,
    headers: dict[str, str] | None,
) -> None:
    """Refuse early on Widevine/PlayReady playlists instead of failing inside ffmpeg."""
    try:
        body, _ = await get_text(session, url, headers=headers or None)
    except FetchError:
        return
    low = body.lower()
    if any(marker in low for marker in DRM_MARKERS):
        raise DrmError("DRM protected (Widevine/PlayReady)")


def looks_like_video(path: Path, item: Item) -> bool:
    return item.kind == VIDEO or path.suffix.lower() in {".mp4", ".webm", ".mov", ".mkv", ".m4v"}


def is_pdf(path: Path, item: Item) -> bool:
    return item.kind == PDF or path.suffix.lower() == ".pdf"
