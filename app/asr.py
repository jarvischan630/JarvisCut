"""逐句转写编排：一个分段一个子进程，串行，失败可见。"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from . import capture, config
from .store import now, read, write

LOCK = "transcribe.lock"


def work_dir(session_id: str, segment: dict) -> Path:
    return config.WORK / session_id / "asr" / segment["id"]


def status(session_id: str) -> dict:
    folder = config.WORK / session_id
    return read(folder / "asr_status.json", {}) or {"status": "idle", "done": 0, "total": 0}


def _save_status(session_id: str, **fields) -> None:
    write(config.WORK / session_id / "asr_status.json", {**fields, "at": now()})


def pending(session_id: str) -> list[dict]:
    out = []
    for segment in capture.scan(session_id):
        folder = work_dir(session_id, segment)
        if (folder / "aligned.json").is_file():
            continue
        out.append(segment)
    return out


def transcribe_one(session_id: str, timeout: int = 7200) -> dict | None:
    """按卡片覆盖排序，只转当前最该转的一段；没有待转就返回 None。"""
    from . import asr_order
    ranked = asr_order.pending_ranked(session_id)
    if not ranked:
        return None
    segment, coverage = ranked[0]
    total = len(capture.scan(session_id))
    done = total - len(ranked)
    _save_status(session_id, status="running", done=done, total=total,
                 current=Path(segment["source"]).name, coverage=coverage, error=None)
    out_dir = work_dir(session_id, segment)
    out_dir.mkdir(parents=True, exist_ok=True)
    job = {
        "source": segment["source"],
        "out_dir": str(out_dir),
        "recorder_project": str(config.YOUTUBE_PARTNER),
        "asr_home": str(config.ASR_HOME),
        "ffmpeg": str(config.FFMPEG),
        "aligner_dir": "models/aligner",
        "room_id": segment.get("room_id"),
        "anchor": segment.get("anchor"),
        "offset": segment.get("t0"),
        "capture": session_id,
        "at": now(),
    }
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    run = subprocess.run([str(config.ASR_PYTHON), "-B", "-X", "utf8",
                          str(Path(__file__).with_name("asr_worker.py"))],
                         input=json.dumps(job, ensure_ascii=False).encode("utf-8"),
                         capture_output=True, timeout=timeout, env=env,
                         creationflags=subprocess.CREATE_NO_WINDOW)
    tail = run.stdout.decode("utf-8", "replace").strip().splitlines()
    try:
        (out_dir / "worker.log").write_text(
            "STDOUT:\n" + run.stdout.decode("utf-8", "replace")[-4000:] +
            "\nSTDERR:\n" + run.stderr.decode("utf-8", "replace")[-4000:], encoding="utf-8")
    except OSError:
        pass
    if run.returncode or not tail:
        message = (run.stderr.decode("utf-8", "replace")[-600:] or "转写进程无输出")
        _save_status(session_id, status="error", done=done, total=total,
                     current=Path(segment["source"]).name, error=message)
        raise RuntimeError(f"分段转写失败：{message}")
    result = json.loads(tail[-1]) if tail[-1].startswith("{") else {}
    if not result.get("ok"):
        _save_status(session_id, status="error", error=result.get("error"), total=total)
        raise RuntimeError(result.get("error") or "转写失败")
    _save_status(session_id, status="running", done=done + 1, total=total, current=None, error=None)
    return {"segment": segment, "coverage": coverage, "result": result}


def transcribe_all(session_id: str, timeout: int = 7200) -> dict:
    """串行处理所有未转写分段；返回最终状态。已经在跑的进程通过锁文件互斥。"""
    folder = config.WORK / session_id
    folder.mkdir(parents=True, exist_ok=True)
    lock = folder / LOCK
    try:
        with lock.open("x", encoding="utf-8") as handle:
            handle.write(now())
    except FileExistsError:
        existing = {}
        try:
            pid = int(lock.read_text(encoding="utf-8").strip()[:0] or 0)
        except ValueError:
            pid = 0
        current = status(session_id)
        if current.get("status") == "running":
            return current
        lock.unlink(missing_ok=True)
    try:
        segments = capture.scan(session_id)
        todo = pending(session_id)
        total = len(segments)
        _save_status(session_id, status="running", done=total - len(todo), total=total, current=None,
                     error=None, started_at=now())
        for segment in todo:
            out_dir = work_dir(session_id, segment)
            out_dir.mkdir(parents=True, exist_ok=True)
            _save_status(session_id, status="running", done=total - len(pending(session_id)), total=total,
                         current=Path(segment["source"]).name, error=None)
            job = {
                "source": segment["source"],
                "out_dir": str(out_dir),
                "recorder_project": str(config.YOUTUBE_PARTNER),
                "asr_home": str(config.ASR_HOME),
                "ffmpeg": str(config.FFMPEG),
                "aligner_dir": "models/aligner",
                "room_id": segment.get("room_id"),
                "anchor": segment.get("anchor"),
                "offset": segment.get("t0"),
                "capture": session_id,
                "at": now(),
            }
            env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
            run = subprocess.run([str(config.ASR_PYTHON), "-B", "-X", "utf8",
                                  str(Path(__file__).with_name("asr_worker.py"))],
                                 input=json.dumps(job, ensure_ascii=False).encode("utf-8"),
                                 capture_output=True, timeout=timeout, env=env,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
            tail = run.stdout.decode("utf-8", "replace").strip().splitlines()
            if run.returncode or not tail:
                message = (run.stderr.decode("utf-8", "replace")[-600:] or "转写进程无输出")
                _save_status(session_id, status="error", done=total - len(pending(session_id)), total=total,
                             current=Path(segment["source"]).name, error=message)
                raise RuntimeError(f"分段转写失败：{message}")
            try:
                result = json.loads(tail[-1])
            except ValueError as exc:
                raise RuntimeError(f"转写回执无法解析：{tail[-1][:200]}") from exc
            if not result.get("ok"):
                _save_status(session_id, status="error", error=result.get("error"), total=total)
                raise RuntimeError(result.get("error") or "转写失败")
        _save_status(session_id, status="finished", done=total, total=total, current=None, error=None,
                     finished_at=now())
        return status(session_id)
    except Exception as exc:
        _save_status(session_id, status="error", error=str(exc)[:600])
        raise
    finally:
        lock.unlink(missing_ok=True)
