from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from app.adapters.base import AdapterError, Ctx
from app.adapters.universal import AutoAdapter
from app.config import Config
from app.services.deepscan import find_items_path, looks_media_url, media_hits

CFG = Config(
    token="x",
    admin_ids={1},
    data_dir=Path("/tmp"),
    db_path=Path("/tmp/x.db"),
    tmp_dir=Path("/tmp"),
    recipes_dir=Path("/tmp"),
    max_upload_mb=49,
    default_daily_extracts=10,
    default_daily_sends=30,
    max_items_per_batch=100,
    require_approval=True,
    public_mode=True,
    send_delay=0,
    download_timeout=5,
    ffmpeg_bin="ffmpeg",
    log_level="INFO",
    drop_pending_updates=True,
)

CTX = Ctx(session=None, cfg=CFG, tg_id=1)  # type: ignore[arg-type]

PAGE = """
<html><head><title>Batch 42 — Zoology</title></head>
<body>
  <a href="/lesson/1">Lecture 1</a>
  <video src="/media/intro.mp4"></video>
  <script>
    window.__DATA__ = {"batch":{"title":"Batch 42","subjects":[
      {"name":"Cell Biology","chapters":[{"title":"L1","video_url":"https://cdn.x.com/a/master.m3u8",
        "pdf_url":"https://cdn.x.com/a/l1.pdf"}]}
    ]}};
  </script>
</body></html>
"""

API = {
    "data": {
        "title": "Batch 42",
        "lessons": [
            {"title": "Pollination", "video": {"hls": "https://cdn.x.com/v/1.m3u8"},
             "notes": "https://cdn.x.com/v/1.pdf"},
            {"title": "Photosynthesis", "video_url": "/stream/2/master.m3u8"},
        ],
    }
}


class DeepscanTest(unittest.TestCase):
    def test_media_hits_finds_nested_files(self) -> None:
        hits = media_hits(API)
        urls = {h.url for h in hits}
        self.assertIn("https://cdn.x.com/v/1.m3u8", urls)
        self.assertIn("https://cdn.x.com/v/1.pdf", urls)
        self.assertIn("/stream/2/master.m3u8", urls)

    def test_items_path(self) -> None:
        self.assertEqual(find_items_path(API), "data.lessons")

    def test_looks_media_url(self) -> None:
        self.assertTrue(looks_media_url("https://cdn.x.com/a/b.mp4"))
        self.assertTrue(looks_media_url("https://cdn.x.com/hls/index.m3u8?token=1"))
        self.assertFalse(looks_media_url("https://cdn.x.com/about"))


class AutoAdapterTest(unittest.IsolatedAsyncioTestCase):
    async def test_reads_html_json_and_api(self) -> None:
        async def fake_get_text(session, url, **kwargs):
            if "api" in url:
                return __import__("json").dumps(API), url
            return PAGE, "https://app.x.com/batch/42"

        with patch("app.adapters.universal.get_text", new=fake_get_text):
            course = await AutoAdapter().extract("https://app.x.com/batch/42", None, CTX)

        urls = [i.url for i in course.items]
        self.assertEqual(course.title, "Batch 42 — Zoology")
        self.assertIn("https://app.x.com/media/intro.mp4", urls)
        self.assertIn("https://cdn.x.com/a/master.m3u8", urls)
        self.assertIn("https://cdn.x.com/a/l1.pdf", urls)
        self.assertIn("https://cdn.x.com/v/1.m3u8", urls)
        # relative link resolved against the page
        self.assertIn("https://app.x.com/stream/2/master.m3u8", urls)
        titles = {i.url: i.title for i in course.items}
        self.assertEqual(titles["https://cdn.x.com/v/1.pdf"], "Pollination")

    async def test_empty_page_raises(self) -> None:
        async def fake_get_text(session, url, **kwargs):
            return "<html><title>x</title><body>login</body></html>", url

        with patch("app.adapters.universal.get_text", new=fake_get_text):
            with self.assertRaises(AdapterError):
                await AutoAdapter().extract("https://app.x.com/batch/42", None, CTX)


if __name__ == "__main__":
    unittest.main()
