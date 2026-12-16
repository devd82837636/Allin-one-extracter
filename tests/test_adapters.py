from __future__ import annotations

import unittest
from unittest.mock import patch

from app.adapters.base import AdapterError, Ctx
from app.adapters.public_html import PublicHtmlAdapter
from app.adapters.recipe_api import RecipeAdapter
from app.config import Config

CFG = Config(
    token="x",
    admin_ids={1},
    data_dir=__import__("pathlib").Path("/tmp"),
    db_path=__import__("pathlib").Path("/tmp/x.db"),
    tmp_dir=__import__("pathlib").Path("/tmp"),
    recipes_dir=__import__("pathlib").Path("/tmp"),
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

HTML = """
<html><head><title>Batch 12 — Physics</title></head>
<body>
  <a href="/files/lecture-01.mp4">Lecture 1 — Kinematics</a>
  <a href="notes/lecture-01.pdf"><span>Notes 1</span></a>
  <a href="javascript:void(0)">ignore me</a>
  <script>var player = {"src": "https://cdn.example.com/hls/lecture-02.m3u8"};</script>
  <p>https://cdn.example.com/extra/lecture-03.mp4</p>
</body></html>
"""


class PublicAdapterTest(unittest.IsolatedAsyncioTestCase):
    async def test_extracts_links_with_titles(self) -> None:
        async def fake_get_text(*args, **kwargs):
            return HTML, "https://site.example.com/batch/12"

        with patch("app.adapters.public_html.get_text", new=fake_get_text):
            course = await PublicHtmlAdapter().extract("https://site.example.com/batch/12", None, CTX)

        urls = [i.url for i in course.items]
        self.assertEqual(course.title, "Batch 12 — Physics")
        self.assertIn("https://site.example.com/files/lecture-01.mp4", urls)
        self.assertIn("https://site.example.com/batch/notes/lecture-01.pdf", urls)
        self.assertIn("https://cdn.example.com/hls/lecture-02.m3u8", urls)
        self.assertIn("https://cdn.example.com/extra/lecture-03.mp4", urls)
        self.assertEqual(len(urls), 4)
        self.assertEqual(course.items[0].title, "Lecture 1 — Kinematics")

    async def test_raises_when_page_has_nothing(self) -> None:
        async def fake_get_text(*args, **kwargs):
            return "<html><body>Login required</body></html>", "https://site.example.com/x"

        with patch("app.adapters.public_html.get_text", new=fake_get_text):
            with self.assertRaises(AdapterError):
                await PublicHtmlAdapter().extract("https://site.example.com/x", None, CTX)


RECIPE = {
    "id": "demo",
    "name": "Demo",
    "match": ["demo.example.com"],
    "base": "https://api.demo.example.com",
    "auth": {
        "required": True,
        "login": {"method": "POST", "path": "/login",
                  "json": {"username": "{username}", "password": "{password}"},
                  "token_path": "data.token"},
        "header": "Authorization",
        "value": "Bearer {token}",
    },
    "batch": {
        "path": "/batch/{batch_id}",
        "id": {"query": "batch_id"},
        "items_path": "data.lessons",
        "title_path": "data.title",
        "map": {
            "title": ["title", "name"],
            "section": ["subject"],
            "video": ["video_url"],
            "pdf": ["pdf_url"],
        },
    },
}

LOGIN_REPLY = {"data": {"token": "tok-123"}}
BATCH_REPLY = {
    "data": {
        "title": "Demo Batch",
        "lessons": [
            {"name": "L1", "subject": "Maths", "video_url": "https://cdn.demo.com/1.mp4",
             "pdf_url": "https://cdn.demo.com/1.pdf"},
            {"title": "L2", "subject": "Maths", "video_url": "https://cdn.demo.com/2.m3u8"},
        ],
    }
}


class RecipeAdapterTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.adapter = RecipeAdapter(RECIPE)

    async def test_login_then_map_items(self) -> None:
        calls = []

        async def fake_get_json(session, url, **kwargs):
            calls.append((url, kwargs))
            return LOGIN_REPLY if url.endswith("/login") else BATCH_REPLY

        with patch("app.adapters.recipe_api.get_json", new=fake_get_json):
            course = await self.adapter.extract(
                "https://demo.example.com/batch?batch_id=77",
                {"username": "u", "password": "p"},
                CTX,
            )

        self.assertEqual(course.title, "Demo Batch")
        self.assertEqual(len(course.items), 3)
        self.assertEqual(course.items[0].kind, "video")
        self.assertEqual(course.items[1].kind, "pdf")
        self.assertEqual(course.items[0].section, "Maths")
        # login call carried the credentials, batch call carried the bearer token
        self.assertEqual(calls[0][1]["json_body"], {"username": "u", "password": "p"})
        self.assertEqual(calls[1][1]["headers"]["Authorization"], "Bearer tok-123")
        self.assertIn("/batch/77", calls[1][0])

    async def test_token_goes_straight_to_header(self) -> None:
        seen = {}

        async def fake_get_json(session, url, **kwargs):
            seen.update(kwargs.get("headers") or {})
            return BATCH_REPLY

        with patch("app.adapters.recipe_api.get_json", new=fake_get_json):
            await self.adapter.extract(
                "https://demo.example.com/batch?batch_id=77", {"token": "abc"}, CTX
            )
        self.assertEqual(seen["Authorization"], "Bearer abc")

    async def test_missing_creds_is_refused(self) -> None:
        with self.assertRaises(AdapterError):
            await self.adapter.extract("https://demo.example.com/batch?batch_id=77", None, CTX)

    def test_match_and_batch_id(self) -> None:
        self.assertTrue(self.adapter.matches("https://demo.example.com/batch?batch_id=1"))
        self.assertFalse(self.adapter.matches("https://other.example.com/x"))
        self.assertEqual(self.adapter._batch_id("https://demo.example.com/b?batch_id=99"), "99")


if __name__ == "__main__":
    unittest.main()
