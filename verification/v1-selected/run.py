"""Offline V1 acceptance through the Workbench HTTP routes; no provider traffic."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import wave
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

SCENE = "20261207-120000-123456789"
OTHER_SCENE = "20261207-130000-123456789"
SKU = "V1-SRT01"
# The unselected second cue uses a distinguishable 1370 Hz marker, all others 440 Hz.
CUES = [
    (1.013, 5.013, "小肚子上身也能遮住。"), (5.013, 6.113, "不选相邻的原声。"),
    (7.013, 18.213, "这是直筒版型，侧面拉伸时可以看到腰线。"),
    (19.013, 32.213, "裤腿宽度刚好，坐下时膝盖位置也比较宽松。"),
    (33.013, 46.613, "日常搭针织衫就可以，平时怎么穿就照那个尺码选。"),
    (47.013, 56.613, "这组专用于超过时长的测试。"),
    (58.013, 64.013, "这组专用于不足时长的测试。"),
]
GOOD = [("hook", [0]), ("proof", [2]), ("detail", [3]), ("close", [4])]
SHORT = [("hook", [0]), ("proof", [2]), ("detail", [6]), ("close", [4])]
LONG = GOOD + [("close", [5])]


class ReplayResponse(io.BytesIO):
    status = 200
    headers = {}


def stamp(seconds):
    ms = round(seconds * 1000)
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def srt(rows):
    return "\n\n".join(f"{i}\n{stamp(a)} --> {stamp(b)}\n{text}"
                       for i, (a, b, text) in enumerate(rows, 1))


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    if not __debug__:
        raise SystemExit("Run the acceptance gate without Python -O.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real-fixture", type=Path, help="Local-only recorded media and preselected sentence manifest")
    args = parser.parse_args()
    run = Path(tempfile.mkdtemp(prefix="run-", dir=HERE))
    for env, name in (("JARVIS_LIBRARY", "library"), ("JARVIS_WORK", "work"),
                      ("JARVIS_RECORDINGS", "recordings"), ("JARVIS_EXPORT_ARCHIVE", "archive")):
        os.environ[env] = str(run / name)
    os.environ["JARVIS_MODEL"] = "off"

    from app import api, config, editing, export_archive, library, render, windows
    from app.store import read, write

    config.SESSION_ROOT = run / "sessions"
    config.ensure_dirs()
    # TestClient's plain instance (not context-managed) dispatches HTTP without starting
    # production capture/processing threads. All paths populated by the test are in run.
    client = TestClient(api.app)
    timings = {}
    results = {}
    suite_start = time.monotonic()

    def fetch(method, url, **kwargs):
        response = client.request(method, url, **kwargs)
        response.raise_for_status()
        return response.json()

    def seed(part, source, subtitle):
        scene, sku, seg_id = part["scene"], part["sku"], part["id"]
        folder = config.SESSION_ROOT / scene
        media = folder / "media"
        write(folder / "session.json", {
            "id": scene, "room_id": scene.rsplit("-", 1)[1],
            "created_at": "2026-12-07T12:00:00+08:00", "recording_root": str(media),
        })
        write(media / f"{seg_id}.ready.json", {
            "id": seg_id, "source": str(source), "source_offset": part.get("offset", 0),
            "duration": part["duration"], "full_decode_check": "passed",
        })
        # Additional local fixture segments are created within one request's cache TTL.
        segment = next(row for row in api.capture.scan(scene, fresh=True) if row["id"] == seg_id)
        imported = fetch("POST", f"/api/sessions/{scene}/segments/{seg_id}/subtitles", json={"srt": subtitle})
        aligned = windows.aligned(segment)
        assert imported["sentences"] == len(aligned["sentences"])
        assert aligned["provider"] == "jianying_srt" and aligned["words"] == []
        assert not windows.aligned_path(segment).with_name("audio.wav").is_file()
        sentences = windows.sentences(segment)
        selected = [sentences[n] for n in part.get("indices", range(len(sentences)))]
        start, end = selected[0]["abs_start"], selected[-1]["abs_end"]
        window = {"id": f"v1-{seg_id}", "start": start, "end": end}
        block = {"verdict": "take", "sku": sku, "text": "", "sentences": selected}
        library.save_window(scene, window, {"coverage": {}, "blocks": [block]}, "2026-12-07", "human")
        rows = fetch("GET", f"/api/styles/{sku}/sentences", params={"session_ids": scene})["sentences"]
        record = next(row for row in library.records(sku=sku, session_ids=[scene]) if row["window_id"] == window["id"])
        return {row["n"]: row["key"] for row in rows if row["record"] == record["id"]}

    def usage(scene, sku):
        rows = fetch("GET", f"/api/styles/{sku}/sentences", params={"session_ids": scene})["sentences"]
        return {row["key"]: row["clips"] for row in rows}

    def receipts(sku):
        return {row["review_id"]: row for row in library.commercial_receipts(sku)}

    def execute(name, scene, sku, groups, *, anchor=False, extra=()):
        started = time.monotonic()
        checkpoints = {}

        def replay(req, **_):
            assert req.full_url == "https://api.b.ai/v1/chat/completions"
            payload = json.loads(req.data)
            candidates = json.loads(payload["messages"][1]["content"].split("\n", 1)[1])
            local_ids = {f"{row['record']}:{row['n']}": sid for sid, row in candidates.items()}
            assert set(local_ids) == {key for _, keys in groups for key in keys} | set(extra)
            assert all(row.get("preferred") and row.get("word_anchors") is False for row in candidates.values())
            shots = [{"role": role, "ids": [local_ids[key] for key in keys], "why": "fixed offline plan"}
                     for role, keys in groups]
            if anchor:
                shots[0]["begin"] = "小肚子"
            plan = {"decision": "approve", "shots": shots}
            checkpoints["planner_response"] = round(time.monotonic() - started, 3)
            return ReplayResponse(json.dumps({
                "id": f"offline-{name}", "choices": [{"finish_reason": "stop",
                                                    "message": {"content": json.dumps(plan)}}],
            }).encode())

        original_export = render.export

        def measured_export(*args, report, **kwargs):
            def measured(stage, percent, detail):
                checkpoints.setdefault(stage, round(time.monotonic() - started, 3))
                report(stage, percent, detail)
            return original_export(*args, report=measured, **kwargs)

        with (patch.object(config, "model_key", return_value="offline-unused"),
              patch.object(editing.urllib.request, "urlopen", side_effect=replay),
              patch.object(render, "export", side_effect=measured_export)):
            job = fetch("POST", "/api/reviews", json={
                "sku": sku, "session_ids": [scene], "style": "classic", "model": "deepseek",
                "selection_mode": "only", "short": True, "export": True,
                "selected": [key for _, keys in groups for key in keys] + list(extra),
            })
            deadline = time.monotonic() + 300
            while not job.get("ended_at"):
                if time.monotonic() > deadline:
                    raise TimeoutError(f"{name}: {job.get('stage')}")
                time.sleep(.05)
                job = fetch("GET", f"/api/jobs/{job['id']}")
        assert job["status"] == "done", job.get("error")
        review_id, = job["result"]["review_ids"]
        timings[name] = {**checkpoints, "total": round(time.monotonic() - started, 3)}
        review = read(editing.review_path(review_id))
        results[name] = {k: review[k] for k in ("id", "status", "reason", "export_error") if k in review}
        return review

    def assert_success(review, scene, sku, requested, groups, before):
        assert review["status"] == "approved" and not review.get("export_error"), review
        receipt = receipts(sku)[review["id"]]
        used = {key for shot in receipt["shots"] for key in shot["sentence_keys"]}
        expected = {key for _, keys in groups for key in keys}
        assert used == expected <= requested, (used, expected, requested)
        assert {shot["session_id"] for shot in receipt["shots"]} == {scene} and receipt["sku"] == sku
        rows = fetch("GET", f"/api/styles/{sku}/sentences", params={"session_ids": scene})["sentences"]
        rows = {row["key"]: row for row in rows}
        for shot, (_, keys) in zip(receipt["shots"], groups, strict=True):
            assert shot["sentence_keys"] == keys, shot["sentence_keys"]
            record = library.record(rows[keys[0]]["record"])
            first, last = (next(row for row in record["sentences"] if row["n"] == rows[k]["n"])
                           for k in (keys[0], keys[-1]))
            assert shot["source"] == record["source"] and first["start"] - 1e-8 <= shot["in_s"]
            assert shot["out_s"] <= last["end"] + 1e-8, (shot, last)
        after = usage(scene, sku)
        assert {key for key in before if after[key] != before[key]} == used
        assert all(receipt["title"] in after[key] for key in used)

        output = Path(receipt["mp4"])
        assert output.is_file() and output.stat().st_size == receipt["bytes"]
        assert read(output.with_suffix(".receipt.json")) == receipt
        assert 900 <= receipt["frames"] <= 1260
        streams = {row["codec_type"]: row for row in render.ffprobe(output)["streams"]}
        assert (streams["video"]["width"], streams["video"]["height"]) == (1080, 1920)
        actual_frames = int(streams["video"]["nb_frames"])
        assert 900 <= actual_frames <= 1260 and abs(actual_frames - receipt["frames"]) <= 1
        assert abs(float(streams["video"]["duration"]) - float(streams["audio"]["duration"])) <= .08
        render.run([config.FFMPEG, "-v", "error", "-xerror", "-i", output,
                    "-map", "0:v", "-map", "0:a", "-f", "null", "NUL"])
        with zipfile.ZipFile(receipt["package"]) as motion:
            assert motion.testzip() is None
            timeline = json.loads(motion.read(".adudir-motion/shots.json"))
            assert len(timeline) == len(groups)
            assert abs(timeline[-1]["end"] - receipt["seconds"]) < .002
            assert r"\q0" in motion.read("assets/captions.ass").decode("utf-8-sig")
        for part, (_, keys) in zip(timeline, groups, strict=True):
            assert len(part["cues"]) == len(keys)
            for cue in part["cues"]:
                assert part["start"] <= cue["start"] < cue["end"] <= part["end"]
        export_archive.archive_ready()
        assert export_archive.status(output.with_suffix(".receipt.json"))["state"] == "archived"
        return receipt

    def unchanged(name, review, before, original_receipts, message):
        assert message in (review.get("reason") or review.get("export_error") or ""), review
        assert usage(SCENE, SKU) == before and receipts(SKU) == original_receipts, name

    if args.real_fixture:
        fixture = json.loads(args.real_fixture.read_text(encoding="utf-8-sig"))
        scene, sku = fixture["scene"], fixture["sku"]
        keys = {}
        inputs = []
        for item in fixture["parts"]:
            source, subtitles = (Path(item[field]).resolve(strict=True) for field in ("source", "srt"))
            keys[item["id"]] = seed({**item, "scene": scene, "sku": sku}, source,
                                    subtitles.read_text(encoding="utf-8-sig"))
            inputs.append({"segment": item["id"], "sealed_segment_id": item.get("sealed_segment_id"),
                           "media_bytes": source.stat().st_size, "media_sha256": sha256(source),
                           "srt_sha256": sha256(subtitles)})
        groups = [(role, [keys[seg_id][n] for n in indices]) for role, seg_id, indices in fixture["shots"]]
        extras = [keys[seg_id][n] for seg_id, n in fixture.get("extra_checked", [])]
        before = usage(scene, sku)
        timings["srt_import_and_material_preparation"] = round(time.monotonic() - suite_start, 3)
        review = execute("selected", scene, sku, groups, extra=extras)
        receipt = assert_success(review, scene, sku, {key for _, keys in groups for key in keys} | set(extras),
                                 groups, before)
        provenance = {"kind": "real sealed local media", "scene": scene, "sku": sku,
                      "segments": inputs, "preselected_sentence_indices": fixture["shots"]}
    else:
        path, silent = run / "source.mp4", run / "no-audio.mp4"
        render.run([config.FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=270x480:rate=30",
                    "-f", "lavfi", "-i", r"aevalsrc=0.2*sin(2*PI*t*(440+930*between(t\,5.013\,6.113))):s=48000",
                    "-t", "66", "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", path])
        render.run([config.FFMPEG, "-v", "error", "-i", path, "-an", "-c:v", "copy", silent])
        def make(scene, sku, seg_id, source):
            return seed({"scene": scene, "sku": sku, "id": seg_id, "duration": 66}, source, srt(CUES))

        keys = make(SCENE, SKU, "with-audio", path)
        original_keys = make(SCENE, SKU, "silent", silent)
        other_scene = make(OTHER_SCENE, SKU, "wrong-scene", path)
        other_sku = make(SCENE, "V1-SRT02", "wrong-sku", path)
        before = usage(SCENE, SKU)
        timings["fixture_ready"] = round(time.monotonic() - suite_start, 3)

        for key in (other_scene[0], other_sku[0]):
            denied = client.post("/api/reviews", json={"sku": SKU, "session_ids": [SCENE],
                                  "selection_mode": "only", "selected": [key], "short": True})
            assert denied.status_code == 409 and "移出当前场次或被重新归款" in denied.json()["detail"], denied.text

        def group(plan, lookup=keys):
            return [(role, [lookup[n] for n in ns]) for role, ns in plan]

        for name, plan, expected in (("undersize", SHORT, "29.0"), ("overage", LONG, "43.0")):
            rejected = execute(name, SCENE, SKU, group(plan))
            assert rejected["status"] == "blocked"
            unchanged(name, rejected, before, {}, expected)
        rejected = execute("unsupported_word_anchor", SCENE, SKU, group(GOOD), anchor=True)
        assert rejected["status"] == "blocked"
        unchanged("unsupported_word_anchor", rejected, before, {}, "只有句级时间码")

        selected = group(GOOD)
        # A checked but unadopted sentence plus an adjacent unchecked marker are separate controls.
        review = execute("selected", SCENE, SKU, selected, extra=[keys[6]])
        receipt = assert_success(review, SCENE, SKU, {key for _, ks in selected for key in ks} | {keys[6]},
                                 selected, before)
        assert receipt["frames"] == 1050, receipt["checks"]
        import numpy as np
        with zipfile.ZipFile(receipt["package"]) as motion, wave.open(io.BytesIO(motion.read("assets/a01.wav"))) as wav:
            sound = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").reshape((-1, 2))
            tail = sound[-7680:, 0] * np.hanning(7680)
            frequencies = np.fft.rfftfreq(len(tail), 1 / wav.getframerate())
            energy = np.abs(np.fft.rfft(tail))
            no_neighbor = float(np.max(energy[(frequencies > 1310) & (frequencies < 1450)]) /
                                np.max(energy[(frequencies > 400) & (frequencies < 480)]))
            assert no_neighbor < .04, no_neighbor
            results["unselected_neighbor_tone_ratio"] = no_neighbor
        before_failure, successful = usage(SCENE, SKU), receipts(SKU)
        failed = execute("source_audio_missing", SCENE, SKU, group(GOOD, original_keys))
        assert failed["status"] == "approved"  # planning succeeded; rendering did not.
        unchanged("source_audio_missing", failed, before_failure, successful, "视频和主播原声")
        provenance = {"kind": "generated testsrc2 + tones and literal synthetic SRT",
                      "same_sku_other_session_and_same_session_other_sku_rejected": True}

    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    dirty = bool(subprocess.check_output(["git", "--no-optional-locks", "status", "--porcelain"], cwd=ROOT))
    summary = {"revision": revision, "dirty": dirty, "output_directory": str(run),
               "network": "provider response replayed, no external traffic", "input": provenance,
               "seconds_from_fixture_not_live": timings, "cases": results,
               "export": {"receipt": str(Path(receipt["mp4"]).with_suffix(".receipt.json")),
                          "mp4_sha256": sha256(receipt["mp4"]), "package": receipt["package"],
                          "bytes": receipt["bytes"], "seconds": receipt["seconds"], "frames": receipt["frames"],
                          "checks": receipt["checks"], "full_decode": "passed"}}
    write(run / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
