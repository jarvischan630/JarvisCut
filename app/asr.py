"""管理本场字幕和可停止的本地诊断转写。"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from threading import Lock

from . import capture, config, windows
from .store import now, read, uid, write

_LOCK = Lock()
_ACTIVE = None


def work_dir(session_id: str, segment: dict) -> Path:
    return config.WORK / session_id / "asr" / segment["id"]


def active() -> dict | None:
    with _LOCK:
        if _ACTIVE is None:
            return None
        return {k: v for k, v in _ACTIVE.items() if k != "process"}


def status(session_id: str, segments: list[dict] | None = None) -> dict:
    current = active()
    if current and current["session_id"] == session_id:
        return current
    saved = read(config.WORK / session_id / "asr_status.json", {}) or {}
    segments = capture.scan(session_id) if segments is None else segments
    done = len(segments) - len(pending(session_id, segments))
    if saved.get("status") in ("running", "stopping"):
        saved = {"status": "interrupted", "error": "上次转写已中断"}
    state = saved.get("status", "waiting" if segments else "idle")
    if segments and done == len(segments):
        state = "finished"
    elif state == "finished":
        state = "waiting"
    return {**saved, "status": state, "done": done, "total": len(segments)}


def pending(session_id: str, segments: list[dict] | None = None) -> list[dict]:
    if segments is None:
        segments = capture.scan(session_id)
    return [segment for segment in segments if windows.aligned_path(segment) is None]


def _terminate(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    run = subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                         capture_output=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
    if run.returncode and process.poll() is None:
        raise RuntimeError(f"停止转写进程失败（PID {process.pid}，退出码 {run.returncode}）")


def stop(session_id: str, task_id: str) -> bool:
    with _LOCK:
        if not _ACTIVE or _ACTIVE["status"] != "running" or (
            _ACTIVE["session_id"], _ACTIVE["task_id"]
        ) != (session_id, task_id):
            return False
        process = _ACTIVE["process"]
        if process is not None:
            _terminate(process)
        _ACTIVE["status"] = "stopping"
        return True


def transcribe_all(session_id: str, timeout: int = 7200) -> dict:
    global _ACTIVE
    segments = capture.scan(session_id)
    todo = pending(session_id, segments)
    job = {"session_id": session_id, "task_id": uid("asr-"), "status": "running",
           "started_at": now(), "done": len(segments) - len(todo), "total": len(segments),
           "current": None, "process": None}
    with _LOCK:
        if _ACTIVE is not None:
            raise RuntimeError(f"本地转写正在处理 {_ACTIVE['session_id']}")
        _ACTIVE = job
    out_path = config.WORK / session_id / "asr_status.json"
    try:
        for segment in todo:
            with _LOCK:
                if job["status"] == "stopping":
                    break
                if windows.aligned(segment) is not None:
                    job["done"] += 1
                    continue
                job["current"] = Path(segment["source"]).name
                out_dir = work_dir(session_id, segment)
                out_dir.mkdir(parents=True, exist_ok=True)
                args = {"source": segment["source"], "out_dir": str(out_dir),
                        "recorder_project": str(config.YOUTUBE_PARTNER), "asr_home": str(config.ASR_HOME),
                        "ffmpeg": str(config.FFMPEG), "aligner_dir": "models/aligner",
                        "room_id": segment.get("room_id"), "anchor": segment.get("anchor"),
                        "offset": segment.get("t0"), "capture": session_id, "at": now()}
                process = subprocess.Popen(
                    [str(config.ASR_PYTHON), "-B", "-X", "utf8", str(Path(__file__).with_name("asr_worker.py"))],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
                    creationflags=subprocess.CREATE_NO_WINDOW)
                job["process"] = process
                write(out_path, {k: v for k, v in job.items() if k != "process"})
            try:
                stdout, stderr = process.communicate(json.dumps(args, ensure_ascii=False).encode("utf-8"),
                                                     timeout=timeout)
            except subprocess.TimeoutExpired:
                with _LOCK:
                    _terminate(process)
                process.communicate()
                raise
            with _LOCK:
                job["process"] = None
                if job["status"] == "stopping":
                    break
                lines = stdout.decode("utf-8", "replace").strip().splitlines()
                if process.returncode or not lines:
                    raise RuntimeError(stderr.decode("utf-8", "replace")[-600:] or "转写进程无输出")
                result = json.loads(lines[-1])
                if not result.get("ok") or windows.aligned(segment) is None:
                    raise RuntimeError(result.get("error") or "转写未生成有效字幕")
                job["done"] += 1
        with _LOCK:
            job["status"] = "stopped" if job["status"] == "stopping" else "finished"
            job["current"] = None
    except Exception as exc:
        with _LOCK:
            if job["process"] is not None:
                _terminate(job["process"])
            job.update(status="error", error=str(exc)[:600])
        raise
    finally:
        with _LOCK:
            _ACTIVE = None
            saved = {k: v for k, v in job.items() if k != "process"}
            write(out_path, {**saved, "at": now()})
    return saved


_TIME = re.compile(r"(\d{2,}):(\d{2}):(\d{2})[,.](\d{3})")


def _seconds(value: str) -> float:
    match = _TIME.fullmatch(value.strip())
    if match is None:
        raise ValueError("SRT 时间码格式有误")
    h, m, s, ms = map(int, match.groups())
    if m >= 60 or s >= 60:
        raise ValueError("SRT 时间码格式有误")
    return h * 3600 + m * 60 + s + ms / 1000


def import_srt(session_id: str, segment: dict, srt: str) -> int:
    srt = srt.lstrip("\ufeff").replace("\r\n", "\n").strip()
    rows = []
    latest = -1
    for block in re.split(r"\n[ \t]*\n", srt):
        lines = block.splitlines()
        if lines and lines[0].strip().isdigit():
            lines.pop(0)
        if len(lines) < 2 or "-->" not in lines[0]:
            raise ValueError("SRT 字幕块缺少时间码或文字")
        start, end = map(_seconds, lines[0].split("-->", 1))
        text = "".join(line.strip() for line in lines[1:])
        if not text or not latest <= start < end <= segment["duration"] + 0.05:
            raise ValueError("SRT 时间码超出本段范围或字幕顺序有误")
        end = min(end, segment["duration"])
        if end <= start:
            raise ValueError("SRT 时间码超出本段范围")
        rows.append({"start": start, "end": end, "text": text})
        latest = start
    with _LOCK:
        if _ACTIVE and session_id == _ACTIVE["session_id"]:
            raise FileExistsError("请先停止本场本地转写")
        if windows.aligned(segment) is not None:
            raise FileExistsError("本段已有字幕")
        write(work_dir(session_id, segment) / "aligned.json",
              {"provider": "jianying_srt", "sentences": rows, "words": []})
    return len(rows)
