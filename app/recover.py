"""孤儿录制块恢复：把只有 raw/*.ts、没有 mp4 收据的录制目录补封成可用分段。

为什么需要：直播断流/重连会新建录制目录；如果进程在封段前被杀（升级、重启、崩溃），
这些块就永远是"只有 TS"的状态。软件重启后必须能把它们接上，而不是从"现在"开始。
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import Path

from . import capture, config
from .store import now, read, write


def _probe(path: Path) -> dict:
    if not config.FFPROBE:
        return {}
    run = subprocess.run([str(config.FFPROBE), "-v", "error", "-show_entries",
                          "format=duration:stream=codec_type", "-of", "json", str(path)],
                         capture_output=True, text=True)
    return json.loads(run.stdout) if run.returncode == 0 and run.stdout else {}


def _decode_ok(path: Path) -> bool:
    run = subprocess.run([str(config.FFMPEG), "-v", "error", "-xerror", "-i", str(path),
                          "-f", "null", "NUL"], capture_output=True, text=True)
    return run.returncode == 0


def seal_folder(folder: Path, room_id: str = "", anchor: str = "") -> dict | None:
    """把一个录制目录重封装 + 校验 + 写收据。返回收据；没有可封内容时返回 None。"""
    raws = sorted((folder / "raw").glob("*.ts"), key=lambda p: p.stat().st_size, reverse=True)
    if not raws:
        return None
    raw = raws[0]
    receipt = folder / (raw.stem + ".ready.json")
    if read(receipt, {}).get("full_decode_check") == "passed":
        return read(receipt)
    mp4 = folder / (raw.stem + ".mp4")
    run = subprocess.run([str(config.FFMPEG), "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                          "-fflags", "+discardcorrupt", "-i", str(raw), "-map", "0:v:0", "-map", "0:a:0",
                          "-c", "copy", "-movflags", "+faststart", str(mp4)], capture_output=True, text=True)
    ok = mp4.is_file() and mp4.stat().st_size > 1000 and _decode_ok(mp4)
    if not ok and raw.is_file():
        repair = folder / (raw.stem + ".repair.mp4")
        subprocess.run([str(config.FFMPEG), "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                        "-fflags", "+discardcorrupt", "-err_detect", "ignore_err", "-i", str(raw),
                        "-map", "0:v:0", "-map", "0:a:0", "-c:v", "libx264", "-threads", "2",
                        "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-movflags", "+faststart",
                        str(repair)], capture_output=True, text=True)
        if repair.is_file():
            repair.replace(mp4)
        ok = mp4.is_file() and _decode_ok(mp4)
    if not ok:
        return None
    data = _probe(mp4)
    duration = float((data.get("format") or {}).get("duration") or 0)
    if duration < 1.0:
        return None
    record = {
        "id": hashlib.sha256(str(mp4).encode()).hexdigest()[:24],
        "status": "ready",
        "created_at": now(),
        "source": str(mp4),
        "raw": str(raw),
        "source_offset": 0.0,
        "duration": round(duration, 3),
        "anchor": anchor or folder.parent.name,
        "auto_cut": False,
        "room_id": room_id,
        "recovered_tail": True,
        "full_decode_check": "passed",
        "damaged_frame_reencoded": True,
    }
    write(receipt, record)
    ingest = folder.parents[3] / "runtime" / "ingest"
    write(ingest / f"{record['id']}.json", record)
    return record


def orphans(session_id: str, min_age: float = 60.0) -> list[Path]:
    """还没被当前录制占用、且 60 秒没再写入的录制目录。"""
    state = capture.monitor_state(session_id)
    session = capture.session_dir(session_id)
    worker = read(session / "worker.json", {}) or {}
    if ((state.get("status") == "stopped" or (session / "runtime" / "STOP").is_file())
            and worker.get("status") in ("running", "starting")
            and capture._alive(worker.get("pid") or 0)):
        return []
    current = str(state.get("session") or "")
    alive = capture._alive(state.get("ffmpeg_pid") or 0) if state.get("ffmpeg_pid") else False
    out = []
    media = capture.media_dir(session_id)
    if not media.is_dir():
        return out
    for record_dir in media.glob("**/raw"):
        if not record_dir.is_dir():
            continue
        # 收据写在录制目录（raw 的上一级），不在 raw 里面。
        parent = record_dir.parent
        if (parent / "part_000000.ready.json").is_file() or list(parent.glob("*.ready.json")):
            continue
        raws = list(record_dir.glob("*.ts"))
        if not raws:
            continue
        if current and str(record_dir.parent) == current and alive:
            continue
        newest = max(raw.stat().st_mtime for raw in raws)
        if time.time() - newest < min_age:
            continue
        out.append(record_dir.parent)
    return out


def seal_orphans(session_id: str, room_id: str = "", anchor: str = "") -> list[dict]:
    sealed = []
    for folder in orphans(session_id):
        try:
            record = seal_folder(folder, room_id, anchor)
        except (OSError, subprocess.SubprocessError):
            continue
        if record:
            sealed.append(record)
    return sealed
