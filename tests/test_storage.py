import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import api, capture, config, export_archive, recover, windows
from app.store import write


class StorageTests(unittest.TestCase):
    def test_scene_timeline_keeps_seal_offsets_across_reconnect(self):
        first = "media/room/12.07/2026-12-07_16-20-07_570940"
        reconnect = "media/room/12.07/2026-12-07_16-35-07_570940"
        segments = [
            {"source": f"{first}/part_000000.mp4", "t0": 0, "duration": 840},
            {"source": f"{reconnect}/part_000000.mp4", "t0": 0, "duration": 22.419},
            {"source": f"{first}/part_000001.mp4", "t0": 840.066, "duration": 35},
        ]
        line = windows.timeline("test", cached={"segments": segments})
        self.assertEqual([row["t0"] for row in line["segments"]], [0, 840.066, 900])
        self.assertEqual(line["end"], 922.419)

    def test_stop_reports_tail_sealing_without_competing_recovery(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.multiple(config, SESSION_ROOT=root, RECORDING_ROOT=root):
                session_id = capture.create("123456", False)["id"]
                session = root / session_id
                raw = session / "media" / "block" / "raw"
                raw.mkdir(parents=True)
                (raw / "part_000000.ts").touch()
                write(session / "worker.json", {"status": "running", "pid": 123})
                with patch.object(capture, "_alive", return_value=True):
                    self.assertEqual(capture.status(session_id)["status"], "recording")
                    self.assertEqual(capture.stop(session_id)["status"], "sealing")
                    self.assertEqual(recover.orphans(session_id, min_age=0), [])
                with patch.object(capture, "_alive", return_value=False):
                    self.assertEqual(recover.orphans(session_id, min_age=0), [raw.parent])

    def test_scene_uses_requested_seal_minutes(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            with patch.multiple(config, SESSION_ROOT=project / "sessions", WORK=project / "work",
                                RECORDING_ROOT=project / "sessions", SEGMENT_SECONDS=1800):
                custom = api.create_session(api.SessionIn(url="123456", track_cards=False, segment_minutes=14))
                default = api.create_session(api.SessionIn(url="654321", track_cards=False))
                self.assertEqual(capture.load(custom["id"])["segment_seconds"], 840)
                self.assertEqual(capture.load(default["id"])["segment_seconds"], 1800)

    def test_scene_listing_uses_project_disk(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            with patch.multiple(config, SESSION_ROOT=project / "sessions", WORK=project / "work",
                                RECORDING_ROOT=project / "slow-recordings"):
                session = capture.create("123456", False)
                with patch.object(capture, "status", side_effect=AssertionError("synchronous disk scan")):
                    self.assertEqual(capture.list_sessions()[0]["id"], session["id"])

    def test_archive_failure_keeps_clip_available_and_then_copies_verified_assets(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            library = root / "library"
            output = library / "exports" / "2026-12-07"
            output.mkdir(parents=True)
            mp4 = output / "part.mp4"
            mp4.write_bytes(b"verified clip")
            receipt = output / "part.receipt.json"
            write(receipt, {"mode": "final", "verified_at": "today", "mp4": str(mp4)})
            destination = root / "archive"
            with patch.multiple(config, LIBRARY=library, WORK=root / "work", EXPORT_ARCHIVE=destination):
                with patch.object(export_archive, "_copy", side_effect=OSError("drive unavailable")):
                    export_archive.archive_ready()
                item, = api.exports()
                self.assertTrue(item["exists"])
                self.assertEqual(item["archive"]["state"], "pending")

                export_archive.archive_ready()
                self.assertEqual(export_archive.status(receipt)["state"], "archived")
                self.assertEqual((destination / output.name / mp4.name).read_bytes(), mp4.read_bytes())
