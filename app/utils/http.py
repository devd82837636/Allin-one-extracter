from __future__ import annotations

import asyncio
import logging
import os
import re
from pathlib import Path
from typing import Callable, Optional

import aiohttp

log = logging.getLogger(__name__)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

DEFAULT_HEADERS = {
    "User-Agent": UA,
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
}


class FetchError(RuntimeError):
    pass


class TooLarge(FetchError):
    pass


def make_session(timeout: int = 60) -> aiohttp.ClientSession:
    return aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=timeout, sock_read=timeout),
        headers=DEFAULT_HEADERS,
    )


async def get_text(
    session: aiohttp.ClientSession,
    url: str,
    *,
    headers: Optional[dict[str, str]] = None,
    cookies: Optional[dict[str, str]] = None,
    data: Optional[dict] = None,
    json_body: Optional[dict] = None,
    method: str = "GET",
) -> tuple[str, str]:
    try:
        async with session.request(
            method.upper(),
            url,
            headers=headers,
            cookies=cookies,
            data=data,
            json=json_body,
            allow_redirects=True,
            ssl=False,
        ) as resp:
            body = await resp.text(errors="ignore")
            if resp.status >= 400:
                raise FetchError(f"HTTP {resp.status} for {url}")
            return body, str(resp.url)
    except aiohttp.ClientError as exc:  # noqa: PERF203
        raise FetchError(f"network error: {exc}") from exc


async def get_json(
    session: aiohttp.ClientSession,
    url: str,
    **kwargs,
) -> object:
    import json as _json

    body, _ = await get_text(session, url, **kwargs)
    try:
        return _json.loads(body)
    except _json.JSONDecodeError:
        # some APIs wrap json in jsonp / html
        match = re.search(r"(\{.*\}|\[.*\])", body, re.S)
        if match:
            try:
                return _json.loads(match.group(1))
            except _json.JSONDecodeError:
                pass
    raise FetchError("response is not valid JSON (page probably needs login)")


def _name_from_headers(resp: aiohttp.ClientResponse, url: str) -> str:
    cd = resp.headers.get("Content-Disposition", "")
    match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^\";]+)"?', cd)
    if match:
        from urllib.parse import unquote

        name = unquote(match.group(1)).strip()
        if name:
            return name
    tail = re.sub(r"[?#].*$", "", url).rstrip("/").split("/")[-1]
    return tail or "file"


async def download(
    session: aiohttp.ClientSession,
    url: str,
    dest_dir: Path,
    *,
    headers: Optional[dict[str, str]] = None,
    cookies: Optional[dict[str, str]] = None,
    max_bytes: int = 49 * 1024 * 1024,
    budget: Optional[Callable[[int], None]] = None,
    fallback_name: str = "file",
) -> Path:
    """Stream a file to disk. Raises TooLarge before writing more than max_bytes."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    if url.startswith("data:"):
        raise FetchError("data urls are not supported")

    async with session.get(url, headers=headers, cookies=cookies, allow_redirects=True, ssl=False) as resp:
        if resp.status >= 400:
            raise FetchError(f"HTTP {resp.status}")
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if ctype.startswith("text/html"):
            raise FetchError("got an HTML page instead of a file (login expired or link is a player page)")

        declared = resp.headers.get("Content-Length")
        if declared and declared.isdigit() and int(declared) > max_bytes:
            raise TooLarge(f"{int(declared)} bytes > limit {max_bytes}")

        name = _name_from_headers(resp, url)
        if not Path(name).suffix:
            ext = _ext_from_ctype(ctype)
            name = name + ext
        safe = re.sub(r'[\\/:*?"<>|\r\n]+', "_", name)[:120] or fallback_name
        path = dest_dir / safe
        idx = 1
        while path.exists():
            path = dest_dir / f"{Path(safe).stem}_{idx}{Path(safe).suffix}"
            idx += 1

        written = 0
        with path.open("wb") as fh:
            async for chunk in resp.content.iter_chunked(256 * 1024):
                written += len(chunk)
                if written > max_bytes:
                    fh.close()
                    path.unlink(missing_ok=True)
                    raise TooLarge(f"exceeds {max_bytes} bytes")
                fh.write(chunk)
                if budget:
                    budget(len(chunk))
        if written == 0:
            path.unlink(missing_ok=True)
            raise FetchError("empty response")
        return path


def _ext_from_ctype(ctype: str) -> str:
    if "pdf" in ctype:
        return ".pdf"
    if ctype.startswith("video/"):
        sub = ctype.split("/", 1)[1].split(";")[0]
        return "." + (sub if sub in {"mp4", "webm", "quicktime"} else "mp4").replace("quicktime", "mov")
    if "mpegurl" in ctype:
        return ".m3u8"
    if "zip" in ctype:
        return ".zip"
    return ""


async def hls_to_mp4(
    m3u8_url: str,
    dest_dir: Path,
    *,
    ffmpeg_bin: str = "ffmpeg",
    headers: Optional[dict[str, str]] = None,
    name_hint: str = "video",
    timeout: int = 900,
) -> Path:
    """Remux an HLS playlist into a single mp4 using ffmpeg (nothing is re-encoded)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / (re.sub(r'[\\/:*?"<>|\r\n]+', "_", name_hint)[:110] + ".mp4")
    header_blob = ""
    if headers:
        header_blob = "".join(f"{k}: {v}\r\n" for k, v in headers.items())

    args = [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y"]
    if header_blob:
        args += ["-headers", header_blob]
    args += [
        "-user_agent", (headers or {}).get("User-Agent", UA),
        "-i", m3u8_url,
        "-c", "copy", "-bsf:a", "aac_adtstoasc",
        str(out),
    ]
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise FetchError("ffmpeg timed out on this playlist")
    if proc.returncode != 0 or not out.exists() or out.stat().st_size == 0:
        msg = (err or b"").decode("utf-8", "ignore")[-400:]
        raise FetchError(f"ffmpeg failed: {msg or 'unknown error'}")
    return out


def cleanup(paths: list[Path], verbose: bool = True) -> None:
    for p in paths:
        try:
            if p and Path(p).exists():
                os.remove(p)
        except OSError:
            if verbose:
                log.debug("could not remove temp file %s", p)
