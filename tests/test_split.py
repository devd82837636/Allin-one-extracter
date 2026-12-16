"""Splitting: anything over the upload limit must still arrive, in order."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from app.services.split import SplitError, split_file, split_pdf

FFMPEG = shutil.which("ffmpeg")


class PdfSplitTest(unittest.TestCase):
    def test_splits_into_parts_under_limit(self) -> None:
        from pypdf import PdfWriter

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notes.pdf"
            writer = PdfWriter()
            for _ in range(12):
                writer.add_blank_page(width=300, height=400)
            with path.open("wb") as fh:
                writer.write(fh)

            parts = split_pdf(path, 1200, max_parts=20)
            self.assertGreater(len(parts), 1)
            self.assertTrue(all(p.stat().st_size <= 1200 for p in parts))
            joined = b"".join(p.read_bytes() for p in parts)
            self.assertIn(b"%PDF", joined)

    def test_unsplittable_type_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "archive.zip"
            path.write_bytes(b"x" * 100)
            with self.assertRaises(SplitError):
                split_pdf(path, 10)


@unittest.skipIf(FFMPEG is None, "ffmpeg is not installed")
class VideoSplitTest(unittest.IsolatedAsyncioTestCase):
    async def test_long_gop_video_is_re_encoded_to_fit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "lecture.mp4"
            subprocess.run(
                [
                    FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc=size=320x240:rate=20",
                    "-t", "6", "-b:v", "900k", str(src),
                ],
                check=True,
            )
            self.assertGreater(src.stat().st_size, 60_000)

            parts = await split_file(src, 60_000, ffmpeg_bin=FFMPEG, max_parts=20)
            self.assertGreater(len(parts), 1)
            self.assertTrue(all(p.stat().st_size <= 60_000 for p in parts))
            self.assertTrue(all(p.suffix == ".mp4" for p in parts))


if __name__ == "__main__":
    unittest.main()
