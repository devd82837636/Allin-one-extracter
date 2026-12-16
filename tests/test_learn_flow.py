"""End-to-end: a real HTTP server that behaves like a coaching app.

Covers the two paths the bot promises:
  * paste a public batch link  -> universal reader finds videos + PDFs
  * /learn with a bare cURL    -> request is replayed, recipe is built, recipe reads the batch
"""

from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app.adapters.base import Ctx
from app.adapters.recipe_api import RecipeAdapter
from app.adapters.universal import AutoAdapter
from app.config import Config
from app.services.recipe_builder import build_recipe, hydrate_calls, parse_curl
from app.utils.http import make_session

BATCH_JSON = {
    "data": {
        "title": "Physics Batch 42",
        "lessons": [
            {
                "title": "Kinematics",
                "video_url": "https://cdn.example.com/v/kinematics/master.m3u8",
                "pdf_url": "https://cdn.example.com/pdf/kinematics.pdf",
            },
            {
                "title": "Newton's Laws",
                "video_url": "https://cdn.example.com/v/newton/index.m3u8",
            },
        ],
    }
}

PAGE = """<html><head><title>Physics Batch 42</title></head><body>
<script>window.__BOOT__ = {"batch":{"name":"Physics Batch 42","files":[
 {"title":"Intro","file_url":"https://cdn.example.com/intro.mp4",
  "notes_url":"https://cdn.example.com/intro.pdf"}]}};</script>
</body></html>"""

TOKEN = "tok-abcdef123456"


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep the test output clean
        pass

    def _send(self, code: int, body: str, ctype: str = "application/json") -> None:
        raw = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/batch/42"):
            self._send(200, PAGE, "text/html")
        elif self.path.startswith("/api/batch/"):
            if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                self._send(401, '{"error":"unauthorized"}')
            else:
                self._send(200, json.dumps(BATCH_JSON))
        else:
            self._send(404, '{"error":"not found"}')

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        if self.path.startswith("/api/batch/"):
            if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                self._send(401, '{"error":"unauthorized"}')
            else:
                self._send(200, json.dumps(BATCH_JSON))
        else:
            self._send(404, '{"error":"not found"}')


class LearnFlowTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        self.cfg = Config(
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
            download_timeout=10,
            ffmpeg_bin="ffmpeg",
            log_level="INFO",
            drop_pending_updates=True,
        )

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def test_public_link_finds_every_file(self) -> None:
        async with make_session(10) as session:
            ctx = Ctx(session=session, cfg=self.cfg, tg_id=1)
            course = await AutoAdapter().extract(f"{self.base}/batch/42", None, ctx)

        urls = {item.url for item in course.items}
        self.assertEqual(course.title, "Physics Batch 42")
        self.assertIn("https://cdn.example.com/intro.mp4", urls)
        self.assertIn("https://cdn.example.com/intro.pdf", urls)

    async def test_learn_from_bare_curl_then_read_batch(self) -> None:
        curl = (
            f"curl '{self.base}/api/batch/42' -X POST "
            f"-H 'authorization: Bearer {TOKEN}' "
            "-H 'content-type: application/json' "
            '--data-raw \'{"batch_id":"42"}\''
        )
        calls = [c for c in [parse_curl(curl)] if c]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].method, "POST")
        self.assertFalse(calls[0].response)  # a cURL copy never carries the reply

        async with make_session(10) as session:
            await hydrate_calls(calls, session)
            self.assertTrue(calls[0].response)

            recipe = build_recipe("phy", calls, f"{self.base}/batch/42", name="PHY")
            self.assertIsNotNone(recipe)
            assert recipe is not None
            self.assertEqual(recipe["batch"]["items_path"], "data.lessons")
            self.assertEqual(recipe["batch"]["map"]["title"], ["title"])

            ctx = Ctx(session=session, cfg=self.cfg, tg_id=1)
            adapter = RecipeAdapter(recipe)
            course = await adapter.extract(
                f"{self.base}/batch/42", {"token": TOKEN}, ctx
            )

        urls = {item.url for item in course.items}
        self.assertEqual(course.title, "Physics Batch 42")
        self.assertIn("https://cdn.example.com/v/kinematics/master.m3u8", urls)
        self.assertIn("https://cdn.example.com/pdf/kinematics.pdf", urls)
        self.assertIn("https://cdn.example.com/v/newton/index.m3u8", urls)
        self.assertEqual(len(course.items), 3)

    async def test_recipe_without_token_is_rejected(self) -> None:
        curl = (
            f"curl '{self.base}/api/batch/42' -X POST "
            f"-H 'authorization: Bearer {TOKEN}' "
            '--data-raw \'{"batch_id":"42"}\''
        )
        calls = [c for c in [parse_curl(curl)] if c]
        async with make_session(10) as session:
            await hydrate_calls(calls, session)
            recipe = build_recipe("phy", calls, f"{self.base}/batch/42")
            assert recipe is not None
            ctx = Ctx(session=session, cfg=self.cfg, tg_id=1)
            with self.assertRaises(Exception):
                await RecipeAdapter(recipe).extract(f"{self.base}/batch/42", None, ctx)


if __name__ == "__main__":
    unittest.main()
