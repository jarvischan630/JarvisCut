"""单元与契约测试：只测被改行为，不追求覆盖率数字。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import capture, cards, classify, library, render, windows  # noqa: E402
from app.store import read  # noqa: E402


class ParseRoomTest(unittest.TestCase):
    def test_direct_room_url(self):
        self.assertEqual(capture.parse_room("https://live.douyin.com/123456789"), "123456789")

    def test_search_url_with_web_rid(self):
        url = "https://www.douyin.com/search/abc?live_web_rid=98765432&type=x"
        self.assertEqual(capture.parse_room(url), "98765432")

    def test_bare_id_and_invalid(self):
        self.assertEqual(capture.parse_room("20251207"), "20251207")
        with self.assertRaises(ValueError):
            capture.parse_room("https://example.com/1")


class BlocksTest(unittest.TestCase):
    def _row(self, n, start, end, text, t0=0.0):
        return {"seg_id": "s1", "source": "x.mp4", "n": n, "start": start, "end": end,
                "abs_start": start + t0, "abs_end": end + t0, "text": text}

    def test_split_on_silence(self):
        rows = [self._row(0, 0, 4, "这条是羊绒的。"), self._row(1, 4.5, 8, "很软。"),
                self._row(2, 20, 24, "下一个款。")]
        blocks = windows.build_blocks(rows)
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[0]["sentences"][0]["n"], 0)
        self.assertEqual(blocks[1]["sentences"][0]["n"], 2)

    def test_blocks_use_absolute_time_for_later_segments(self):
        """第 2 段（t0=1800）起，块的起止必须是绝对秒，否则卡片区间对不上。"""
        rows = [self._row(0, 0, 5, "这条羊绒衫很软。", t0=1800.0)]
        blocks = windows.build_blocks(rows)
        self.assertEqual(blocks[0]["start"], 1800.0)
        self.assertEqual(blocks[0]["end"], 1805.0)

    def test_coverage_detects_missing(self):
        blocks = [{"id": "b001"}, {"id": "b002"}, {"id": "b003"}]
        result = windows.coverage(blocks, {"b001": "take", "b002": "idle"})
        self.assertEqual(result["missing"], 1)
        self.assertLess(result["coverage"], 1)


class SegmentStartTest(unittest.TestCase):
    def test_real_liveclip_directory(self):
        path = r"E:\DemoLib\sessions\x\media\示例主播\03.14\2026-03-14_11-22-33_123456\part_000000.mp4"
        moment = windows._segment_start(path)
        self.assertIsNotNone(moment)
        self.assertEqual((moment.month, moment.day, moment.hour, moment.minute, moment.second),
                         (3, 14, 11, 22, 33))

    def test_legacy_directory(self):
        path = r"E:\x\media\示例主播\03.14\091122\part_000000.mp4"
        moment = windows._segment_start(path)
        self.assertIsNotNone(moment)
        self.assertEqual(moment.hour, 9)


class SplitOnCardChangeTest(unittest.TestCase):
    def test_block_is_cut_at_switch(self):
        rows = [{"seg_id": "s1", "n": 0, "start": 0.0, "end": 5.0, "abs_start": 0.0, "abs_end": 5.0, "text": "A款"},
                {"seg_id": "s1", "n": 1, "start": 5.5, "end": 10.0, "abs_start": 5.5, "abs_end": 10.0, "text": "B款"}]
        blocks = windows.build_blocks(rows)
        self.assertEqual(len(blocks), 1)  # 静音 0.5s 不够断开
        events = [{"sku": "A", "at_abs": 0.0, "last_abs": 4.0},
                  {"sku": "B", "at_abs": 6.0, "last_abs": 10.0}]
        parts = classify.split_on_card_change(blocks, events)
        self.assertEqual(len(parts), 2)
        self.assertTrue(parts[0]["text"].startswith("A"))
        self.assertTrue(parts[1]["text"].startswith("B"))


class CardsTest(unittest.TestCase):
    def test_projection_and_dominant(self):
        import datetime as dt
        start = dt.datetime(2026, 12, 7, 12, 0, 0, tzinfo=dt.timezone(dt.timedelta(hours=8)))
        rows = [
            {"at": (start + dt.timedelta(seconds=10)).isoformat(), "state": "card", "title": "A款",
             "sku": "XY-6MZ2518", "price": "254"},
            {"at": (start + dt.timedelta(seconds=40)).isoformat(), "state": "card", "title": "A款",
             "sku": "XY-6MZ2518", "price": "254"},
            {"at": (start + dt.timedelta(seconds=120)).isoformat(), "state": "card", "title": "B款",
             "sku": "XM-XPC7036", "price": "399"},
        ]
        events = cards.projection(rows, start, 0, 0, 200)
        self.assertEqual([e["sku"] for e in events], ["XY-6MZ2518", "XM-XPC7036"])
        self.assertGreater(events[0]["last_seen_seconds"], events[0]["at_seconds"])
        sku, ratio = cards.dominant_sku(events, 0, 60)
        self.assertEqual(sku, "XY-6MZ2518")
        self.assertGreater(ratio, 0.3)


class RuleClassifyTest(unittest.TestCase):
    def _block(self, bid, start, end, text):
        return {"id": bid, "start": start, "end": end, "text": text, "sentences": []}

    def test_take_idle_pending(self):
        events = [{"sku": "XY-6MZ2518", "at_abs": 0, "last_abs": 30,
                   "at_seconds": 0, "last_seen_seconds": 30, "price": "254", "title": "A款"}]
        blocks = [
            self._block("b001", 0, 20, "这条羊绒衫上身很显瘦，尺码按平时买。"),
            self._block("b002", 40, 50, "点点关注，福袋马上开。"),
            self._block("b003", 60, 80, "这个版型是收腰的，面料很厚。"),
        ]
        rows = classify.rule_blocks(blocks, events, {"XY-6MZ2518"})
        kinds = {row["id"]: row["verdict"] for row in rows}
        self.assertEqual(kinds["b001"], "take")
        self.assertEqual(kinds["b002"], "idle")
        self.assertEqual(kinds["b003"], "pending")
        self.assertEqual(rows[1]["subtype"], "福利")


class LibraryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old = (library.config.LIBRARY, library.config.WORK)
        library.config.LIBRARY = self.root / "lib"
        library.config.WORK = self.root / "work"
        library._CACHE.update(mtime=None, rows=[])

    def tearDown(self):
        library.config.LIBRARY, library.config.WORK = self._old
        library._CACHE.update(mtime=None, rows=[])
        self.tmp.cleanup()

    def _window(self):
        sentence = {"seg_id": "seg1", "source": str(self.root / "a.mp4"), "n": 0,
                    "start": 0.0, "end": 5.0, "abs_start": 10.0, "abs_end": 15.0,
                    "text": "这条羊绒衫很软。"}
        return {"id": "w0001", "segment_id": "seg1", "start": 0.0, "end": 600.0,
                "sentences": [sentence], "text": sentence["text"]}

    def test_save_window_is_idempotent(self):
        window = self._window()
        analysis = {"blocks": [{"id": "b001", "verdict": "take", "sku": "XY-6MZ2518", "subtype": None,
                                "reason": "卡片覆盖", "selling_points": ["羊绒"], "confidence": 0.8,
                                "start": 0.0, "end": 5.0, "text": window["text"],
                                "sentences": window["sentences"]}],
                    "events": [{"sku": "XY-6MZ2518", "title": "A款", "price": "254",
                                "at_seconds": 0, "last_seen_seconds": 5}],
                    "coverage": {"blocks": 1, "coverage": 1.0}, "by": "rule"}
        first = library.save_window("sess1", window, analysis, "2026-12-07", "rule")
        second = library.save_window("sess1", window, analysis, "2026-12-07", "rule")
        self.assertEqual(first["written"]["take"], 1)
        self.assertEqual(second["written"]["skipped"], 1)
        takes = library.records(kind="take", sku="XY-6MZ2518")
        self.assertEqual(len(takes), 1)
        style = read(library.config.LIBRARY / "styles" / "XY-6MZ2518" / "style.json")
        self.assertEqual(style["sku"], "XY-6MZ2518")
        self.assertEqual(library.styles()[0]["take_seconds"], 5.0)

    def test_idle_goes_to_unused_library(self):
        window = self._window()
        analysis = {"blocks": [{"id": "b001", "verdict": "idle", "sku": None, "subtype": "福利",
                                "reason": "场控", "selling_points": [], "confidence": 0.1,
                                "start": 0.0, "end": 5.0, "text": "点点关注",
                                "sentences": window["sentences"]}],
                    "events": [], "coverage": {"blocks": 1, "coverage": 1.0}, "by": "rule"}
        library.save_window("sess1", window, analysis, "2026-12-07", "rule")
        days = library.idle_days()
        self.assertEqual(days[0]["date"], "2026-12-07")
        self.assertEqual(days[0]["subtypes"].get("福利"), 1)


class MusicTest(unittest.TestCase):
    def test_bed_resampled_to_output_rate(self):
        from app import music
        bed = music.bed(3.0, "暖调电钢琴")
        self.assertEqual(bed.shape[0], 24000 * 3)
        converted = music.to_rate(bed, music.RATE, 48000)
        self.assertEqual(converted.shape[0], 48000 * 3)
        self.assertEqual(converted.shape[1], 2)


class RenderPlanTest(unittest.TestCase):
    def test_plan_frames_and_cues(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "a.mp4"
            source.write_bytes(b"0")
            takes = [{"id": "t1", "source": str(source), "local_in": 0.0, "local_out": 6.0,
                      "sentences": [{"n": 0, "start": 0.0, "end": 6.0, "text": "这条羊绒衫很软很好看"}],
                      "text": "这条羊绒衫很软很好看", "sku": "A"}]
            plan = render.build_plan(takes)
            self.assertEqual(plan["frames"], round(6.0 / 1.2 * 30))
            self.assertAlmostEqual(plan["seconds"], 5.0, places=2)
            self.assertTrue(plan["shots"][0]["cues"])
            cue = plan["shots"][0]["cues"][0]
            self.assertLessEqual(cue["end"], 5.0 + 0.01)

    def test_ass_time(self):
        self.assertEqual(render.ass_time(3661.5), "1:01:01.50")


if __name__ == "__main__":
    unittest.main(verbosity=2)
