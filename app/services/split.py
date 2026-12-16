"""Split files that are bigger than Telegram's upload limit.

Bots can only push up to 50 MB per file (49 MB is the safe default). A one-hour
lecture or a 200-page PDF is usually bigger, so instead of skipping it we cut it
into ordered parts and send them one after another.
"""

from __future__ import annotations

import asyncio
import io
import logging
import math
import re
import shutil
from pathlib import Path

log = logging.getLogger(__name__)

VIDEO_SUFFIXES = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".ts", ".flv", ".avi"}


class SplitError(RuntimeError):
    pass


async def split_file(
    path: Path,
    max_bytes: int,
    *,
    ffmpeg_bin: str = "ffmpeg",
    max_parts: int = 30,
) -> list[Path]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return split_pdf(path, max_bytes, max_parts=max_parts)
    if suffix in VIDEO_SUFFIXES:
        return await split_video(path, max_bytes, ffmpeg_bin=ffmpeg_bin, max_parts=max_parts)
    raise SplitError("this file type cannot be split")


# ------------------------------------------------------------------ video
async def split_video(
    path: Path,
    max_bytes: int,
    *,
    ffmpeg_bin: str = "ffmpeg",
    max_parts: int = 30,
) -> list[Path]:
    size = path.stat().st_size
    est_parts = math.ceil(size / max(1, int(max_bytes * 0.85)))
    if est_parts > max_parts:
        raise SplitError(f"would need {est_parts} parts")

    duration = await _duration(path, ffmpeg_bin)
    if not duration:
        raise SplitError("could not read the video duration")

    out_dir = path.parent / f"{path.stem}_parts"

    def _reset() -> None:
        shutil.rmtree(out_dir, ignore_errors=True)
        out_dir.mkdir(parents=True, exist_ok=True)

    def _fits(parts: list[Path]) -> bool:
        return bool(parts) and len(parts) <= max_parts and all(
            p.stat().st_size <= max_bytes for p in parts
        )

    # 1) lossless: cut on keyframes, shrinking the segment each time.
    #    Cheap and instant, but a video with a single long GOP cannot be cut this way.
    seg = max(10.0, duration / max(2, est_parts) * 0.8)
    _reset()
    for factor in (1.0, 0.6, 0.35):
        try:
            parts = await _segment(path, out_dir, max(3.0, seg * factor), ffmpeg_bin)
        except SplitError:
            parts = []
        if _fits(parts):
            return parts
        _reset()

    # 2) re-encode to a bitrate that actually fits the budget, then cut.
    #    Slower, but works on every file (long GOP, high bitrate, VFR).
    seg_len = max(3.0, duration / max(2, est_parts))
    bitrate = int(max_bytes * 8 / seg_len * 0.75)
    bitrate = max(120_000, min(bitrate, 12_000_000))
    for _ in range(3):
        _reset()
        try:
            parts = await _transcode_segment(path, out_dir, seg_len, bitrate, ffmpeg_bin)
        except SplitError:
            parts = []
        if _fits(parts):
            return parts
        bitrate = max(80_000, int(bitrate * 0.6))

    shutil.rmtree(out_dir, ignore_errors=True)
    raise SplitError("parts are still over the limit")


async def _transcode_segment(
    path: Path,
    out_dir: Path,
    seg: float,
    bitrate: int,
    ffmpeg_bin: str,
) -> list[Path]:
    """Re-encode at a byte budget, then segment — the fallback for uncuttable files."""
    pattern = out_dir / f"part_%03d{path.suffix or '.mp4'}"
    args = [
        ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(path),
        "-map", "0:v:0?", "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", "veryfast", "-b:v", str(bitrate),
        "-maxrate", str(int(bitrate * 1.4)), "-bufsize", str(int(bitrate * 2)),
        "-c:a", "aac", "-b:a", "96k",
        "-force_key_frames", f"expr:gte(t,n_forced*{seg:.1f})",
        "-f", "segment", "-segment_time", f"{seg:.1f}",
        "-reset_timestamps", "1",
        str(pattern),
    ]
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        _, err = await asyncio.wait_for(proc.communicate(), timeout=3600)
    except asyncio.TimeoutError:
        proc.kill()
        raise SplitError("ffmpeg timed out while re-encoding")
    if proc.returncode != 0:
        raise SplitError((err or b"").decode("utf-8", "ignore")[-200:] or "ffmpeg failed")
    return sorted(p for p in out_dir.glob("part_*") if p.stat().st_size > 0)


async def _segment(path: Path, out_dir: Path, seg: float, ffmpeg_bin: str) -> list[Path]:
    pattern = out_dir / f"part_%03d{path.suffix or '.mp4'}"
    args = [
        ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(path),
        "-c", "copy", "-map", "0",
        "-f", "segment", "-segment_time", f"{seg:.1f}",
        "-reset_timestamps", "1",
        str(pattern),
    ]
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        _, err = await asyncio.wait_for(proc.communicate(), timeout=1800)
    except asyncio.TimeoutError:
        proc.kill()
        raise SplitError("ffmpeg timed out while splitting")
    if proc.returncode != 0:
        raise SplitError((err or b"").decode("utf-8", "ignore")[-200:] or "ffmpeg failed")
    return sorted(p for p in out_dir.glob("part_*") if p.stat().st_size > 0)


async def _duration(path: Path, ffmpeg_bin: str) -> float:
    probe = shutil.which("ffprobe") or ffmpeg_bin.replace("ffmpeg", "ffprobe")
    try:
        proc = await asyncio.create_subprocess_exec(
            probe, "-v", "error", "-show_entries", "format=duration",
            "-of", "default=nw=1:nk=1", str(path),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=60)
    except (OSError, asyncio.TimeoutError):
        return 0.0
    try:
        return float((out or b"0").decode().strip() or 0)
    except ValueError:
        return 0.0


# ------------------------------------------------------------------ pdf
def split_pdf(path: Path, max_bytes: int, *, max_parts: int = 30) -> list[Path]:
    try:
        from pypdf import PdfReader, PdfWriter
    except ImportError as exc:  # pragma: no cover - dependency is in requirements
        raise SplitError("pdf splitting is unavailable on this host") from exc

    try:
        reader = PdfReader(str(path))
        total = len(reader.pages)
    except Exception as exc:  # noqa: BLE001 - damaged / not really a pdf
        raise SplitError(f"cannot read this pdf ({type(exc).__name__})") from exc
    if total == 0:
        raise SplitError("empty pdf")

    sizes: list[int] = []
    for page in reader.pages:
        buf = io.BytesIO()
        writer = PdfWriter()
        writer.add_page(page)
        writer.write(buf)
        sizes.append(len(buf.getvalue()))

    budget = int(max_bytes * 0.92)
    chunks: list[list[int]] = []
    current: list[int] = []
    current_size = 0
    for idx, size in enumerate(sizes):
        if current and current_size + size > budget:
            chunks.append(current)
            current, current_size = [], 0
        current.append(idx)
        current_size += size
    if current:
        chunks.append(current)

    if len(chunks) > max_parts:
        raise SplitError(f"would need {len(chunks)} parts")

    out: list[Path] = []
    for number, chunk in enumerate(chunks, start=1):
        writer = PdfWriter()
        for idx in chunk:
            writer.add_page(reader.pages[idx])
        target = path.parent / f"{path.stem}_part{number:02d}.pdf"
        with target.open("wb") as fh:
            writer.write(fh)
        out.append(target)
    return out


def cleanup_parts(parts: list[Path]) -> None:
    for part in parts:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
