import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import config, editing, render
from app.store import write


class ReceiptAttributionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.library = Path(directory.name)
        override = patch.object(config, "LIBRARY", self.library)
        override.start()
        self.addCleanup(override.stop)
        self.exports = self.library / "exports" / "2026-12-07"
        self.exports.mkdir(parents=True)
        source = {"id": "record-1", "source": "sealed.mp4"}
        self.sources = {
            "selected": (source, {"n": 0, "start": 0.0, "end": 10.0}),
            "neighbor": (source, {"n": 1, "start": 10.0, "end": 11.0}),
        }

    def receipt(self, title, *, exact=None, verified=True, mp4=True):
        path = self.exports / f"{title}.mp4"
        if mp4:
            path.touch()
        shot = {"source": "sealed.mp4", "in_s": 0.0, "out_s": 10.4}
        if exact is not None:
            shot["sentence_keys"] = exact
        write(path.with_suffix(".receipt.json"), {
            "title": title, "sku": "SRT-01", "mode": "final",
            "verified_at": "2026-12-07T12:00:00+08:00" if verified else None,
            "mp4": str(path), "shots": [shot],
        })

    def test_final_adopted_ids_do_not_mark_adjacent_overlap(self):
        self.receipt("exact", exact=["record-1:0"])
        self.assertEqual(editing.sentence_usage("SRT-01", self.sources), {
            "selected": ["exact"], "neighbor": [],
        })

    def test_only_legacy_receipts_use_overlap(self):
        self.receipt("legacy")
        self.receipt("explicit-empty", exact=[])
        self.assertEqual(editing.sentence_usage("SRT-01", self.sources), {
            "selected": ["legacy"], "neighbor": ["legacy"],
        })

    def test_missing_output_and_unverified_receipt_do_not_mark_usage(self):
        self.receipt("unverified", exact=["record-1:0"], verified=False)
        self.receipt("deleted-file", exact=["record-1:1"], mp4=False)
        self.assertEqual(editing.sentence_usage("SRT-01", self.sources), {
            "selected": [], "neighbor": [],
        })


class ShortRenderGateTests(unittest.TestCase):
    def test_every_reviewed_short_export_enforces_quantized_frame_range(self):
        # The final 1261 frames can result from expanding word-anchored
        # cuts that the initial planner estimated to be within 42 seconds.
        with tempfile.TemporaryDirectory() as directory, patch.object(
            config, "WORK", Path(directory) / "work"
        ), patch.object(config, "FFMPEG", Path(__file__)), patch.object(
            config, "FFPROBE", Path(__file__)
        ), patch.object(render, "build_plan", return_value={"seconds": 42.033, "frames": 1261, "shots": [{}]}), patch.object(
            render, "_encode_shot", side_effect=render.RenderError("unexpected encoding")
        ):
            with self.assertRaisesRegex(render.RenderError, "30–42"):
                render.export([{}], "out-of-range", Path(directory) / "final",
                              style="official", review_id="r-test", short=True)
            self.assertFalse((Path(directory) / "final").exists())


class SentenceTimingTests(unittest.TestCase):
    def test_real_srt_import_can_plan_without_wav_or_word_timestamps(self):
        from app import asr
        with tempfile.TemporaryDirectory() as directory, patch.object(
            config, "WORK", Path(directory)
        ), patch.object(render, "_stream_starts", return_value=(0.0, 0.095)):
            source = Path(directory) / "sealed.mp4"
            source.touch()
            segment = {"id": "part-03", "session_id": "scene", "source": str(source), "duration": 8.0}
            asr.import_srt("scene", segment, "1\n00:00:01,013 --> 00:00:05,028\n同款实拍保留原声")
            record = {"id": "record-1", "session_id": "scene", "seg_id": "part-03", "source": str(source),
                      "local_in": 1.013, "local_out": 5.028,
                      "sentences": [{"n": 0, "start": 1.013, "end": 5.028, "text": "同款实拍保留原声"}]}
            try:
                shot = render.build_plan([record], commercial=True)["shots"][0]
            except render.RenderError as exc:
                self.fail(str(exc))
            self.assertEqual(shot["sentence_keys"], ["record-1:0"])
            self.assertEqual(shot["video_start"], 0.095)
            self.assertGreaterEqual(shot["in_s"], 1.013)
            self.assertLessEqual(shot["out_s"], 5.028)
            self.assertEqual(shot["frames"], 100)
            self.assertEqual(shot["cues"], [{"start": 0.0, "end": 3.333, "text": "同款实拍保留原声"}])
            with self.assertRaisesRegex(render.RenderError, "逐字"):
                render.build_plan([{**record, "edit_begin": "同款"}], commercial=True)


    def test_grouped_contiguous_shot_keeps_ids_from_both_source_records(self):
        from app import asr
        with tempfile.TemporaryDirectory() as directory, patch.object(
            config, "WORK", Path(directory)
        ), patch.object(render, "_stream_starts", return_value=(0.0, 0.0)):
            source = Path(directory) / "sealed.mp4"
            source.touch()
            segment = {"id": "part-03", "session_id": "scene", "source": str(source), "duration": 42.0}
            captions = ["小肚子上身也能遮住。", "这条是直筒裤。", "拉开看得到宽度。", "日常搭配针织衫。"]
            times = ["00:00:01,000 --> 00:00:05,000", "00:00:06,000 --> 00:00:16,000",
                     "00:00:16,000 --> 00:00:26,000", "00:00:27,000 --> 00:00:40,000"]
            asr.import_srt("scene", segment, "\n\n".join(
                f"{n + 1}\n{timecode}\n{text}" for n, (timecode, text) in enumerate(zip(times, captions))))
            sentences = [{"n": n, **row} for n, row in enumerate(asr.windows.aligned(segment)["sentences"])]
            first = {"id": "first", "session_id": "scene", "seg_id": "part-03", "source": str(source)}
            second = {**first, "id": "second"}
            sources = {str(n): (first if n < 2 else second, row) for n, row in enumerate(sentences)}
            plan = {"decision": "approve", "shots": [
                {"role": "hook", "ids": ["0"], "why": "opener"},
                {"role": "proof", "ids": ["1", "2"], "why": "joined at the take record boundary"},
                {"role": "close", "ids": ["3"], "why": "complete close"},
            ]}
            takes = editing.validate(plan, sources, "classic", short=True)
            rendered = render.build_plan(takes, commercial=True)
            self.assertEqual(rendered["shots"][1]["sentence_keys"], ["first:1", "second:2"])


    def test_word_anchors_keep_only_the_source_sentences_that_retain_words(self):
        import wave

        with tempfile.TemporaryDirectory() as directory, patch.object(
            config, "WORK", Path(directory)
        ), patch.object(render, "_stream_starts", return_value=(0.0, 0.0)):
            source = Path(directory) / "sealed.mp4"
            source.touch()
            row1 = {"n": 0, "start": .3, "end": .75, "text": "前半"}
            row2 = {"n": 1, "start": 1.0, "end": 1.6, "text": "后半"}
            folder = Path(directory) / "scene/asr/word-segment"
            write(folder / "aligned.json", {
                "duration": 3,
                "sentences": [{**row1, "word_start": 0, "word_end": 0},
                              {**row2, "word_start": 1, "word_end": 1}],
                "words": [{**row1, "display": "前半。"}, {**row2, "display": "后半。"}],
            })
            with wave.open(str(folder / "audio.wav"), "wb") as wav:
                wav.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
                wav.writeframes(bytes(3 * 48000 * 2))
            record = {"id": "first", "session_id": "scene", "seg_id": "word-segment",
                      "source": str(source), "edit_begin": "后半", "edit_end": "后半",
                      "sentences": [row1, row2], "sentence_keys": {0: "first:0", 1: "second:1"}}
            shot = render.build_plan([record], commercial=True)["shots"][0]
            self.assertEqual(shot["sentence_keys"], ["second:1"])
            self.assertEqual([cue["text"] for cue in shot["cues"]], ["后半"])
            self.assertGreater(shot["in_s"], row1["end"])
