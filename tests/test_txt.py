from __future__ import annotations

import unittest

from app.export.txt import parse, render, summarize
from app.models import PDF, VIDEO, Course, Item
from app.utils.text import jget, safe_name


class TxtRoundTripTest(unittest.TestCase):
    def setUp(self) -> None:
        self.course = Course(
            title="Physics Wallah — Batch X",
            source="https://example.com/batch?id=42",
            adapter="pe",
            items=[
                Item(title="Kinematics L1", url="https://cdn.example.com/1.m3u8", kind=VIDEO,
                     section="Physics", chapter="Kinematics", number=1),
                Item(title="Kinematics notes", url="https://cdn.example.com/1.pdf", kind=PDF,
                     section="Physics", chapter="Kinematics", number=2),
                Item(title="Thermo [doubt] #2", url="https://cdn.example.com/2.mp4", kind=VIDEO,
                     section="Chemistry", number=3),
            ],
        )

    def test_render_then_parse(self) -> None:
        blob = render(self.course)
        self.assertIn("#BATCHX 1", blob)
        back = parse(blob)

        self.assertEqual(back.title, self.course.title)
        self.assertEqual(back.adapter, "pe")
        self.assertEqual(back.source, self.course.source)
        self.assertEqual(len(back.items), 3)
        self.assertEqual([i.kind for i in back.items], [VIDEO, PDF, VIDEO])
        self.assertEqual([i.url for i in back.items], [i.url for i in self.course.items])
        self.assertEqual(back.items[0].section, "Physics")
        self.assertEqual(back.items[0].chapter, "Kinematics")
        self.assertIn("Thermo", back.items[2].title)

    def test_parse_is_idempotent_across_two_passes(self) -> None:
        once = render(self.course)
        twice = render(parse(once))
        self.assertEqual(once.strip(), twice.strip())

    def test_plain_link_list(self) -> None:
        blob = (
            "1. Motion L1\n"
            "https://cdn.example.com/motion1.mp4\n"
            "2. Motion notes\n"
            "https://cdn.example.com/motion1.pdf\n"
            "https://cdn.example.com/random.mp4\n"
        )
        course = parse(blob)
        self.assertEqual(len(course.items), 3)
        self.assertEqual(course.items[0].title, "Motion L1")
        self.assertEqual(course.items[0].kind, VIDEO)
        self.assertEqual(course.items[1].kind, PDF)
        self.assertEqual(course.items[2].title, "random")

    def test_duplicates_are_dropped(self) -> None:
        blob = "https://a.example.com/x.pdf\nhttps://a.example.com/x.pdf\n"
        self.assertEqual(len(parse(blob).items), 1)

    def test_summary(self) -> None:
        self.assertEqual(summarize(self.course), "2 videos · 1 PDFs")

    def test_safe_name(self) -> None:
        self.assertEqual(safe_name("a/b\\c:d*e"), "a_b_c_d_e")
        self.assertEqual(safe_name(""), "file")


class PathHelperTest(unittest.TestCase):
    def test_jget(self) -> None:
        data = {"data": {"items": [{"title": "a"}, {"title": "b"}], "next": None}}
        self.assertEqual(jget(data, "data.items.1.title"), "b")
        self.assertIsNone(jget(data, "data.next"))
        self.assertEqual(jget(data, "data.items"), data["data"]["items"])
        self.assertEqual(jget(data, "missing.deep"), None)
        self.assertEqual(jget([1, 2, 3], "1"), 2)


if __name__ == "__main__":
    unittest.main()
