"""在 Youtube-Partner 的录制环境里跑一场收流（子进程）。

调用方：app/capture.py。只用本进程内的模块全局，不碰上游项目的配置与状态。
"""
from __future__ import annotations

import ctypes
import json
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path


def main() -> int:
    job_path = Path(sys.argv[1]).resolve()
    task = json.loads(job_path.read_text(encoding="utf-8"))
    session = job_path.parent

    sys.path.insert(0, str(task["recorder_project"]))
    from liveclip import common, monitor, recorder

    cfg = common.config()
    runtime = session / "runtime"
    logs = session / "logs"
    runtime.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)
    # 这三个模块的全局只属于本子进程；上游项目自己的状态不受影响。
    for module in (common, monitor, recorder):
        module.DATA = runtime
        module.LOGS = logs
    cfg.update(
        recording_root=task["recording_root"],
        recording_fallback_root=None,
        segment_seconds=task["segment_seconds"],
        poll_seconds=30,
    )
    room = {
        "id": task["room_id"],
        "room_url": task["room_url"],
        "share_url": task["room_url"],
        "expected_anchor_keyword": "",
        "hours": [0, 24],
        "stop_after_live": True,
        "auto_cut": False,
    }
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    common.atomic_json(session / "worker.json", {"pid": os.getpid(), "status": "running", "started_at": common.now()})
    if os.name == "nt":
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)

    card_reader = None
    try:
        if task.get("track_cards"):
            reader = Path(task["card_reader"])
            with (logs / "cards.log").open("ab") as output:
                card_reader = subprocess.Popen(
                    [str(task["powershell"]), "-NoProfile", "-NonInteractive", "-File", str(reader),
                     "-Room", str(task["room_id"]), "-Journal", str(session / "cards.jsonl"),
                     "-OwnerPid", str(os.getpid())],
                    stdout=output, stderr=output, creationflags=subprocess.CREATE_NO_WINDOW,
                )
        monitor.watch(room, cfg, stop)
    except Exception as exc:  # noqa: BLE001 - 错误必须落盘可见
        common.atomic_json(session / "worker.json",
                           {"pid": os.getpid(), "status": "error", "error": str(exc), "ended_at": common.now()})
        raise
    else:
        common.atomic_json(session / "worker.json",
                           {"pid": os.getpid(), "status": "stopped", "ended_at": common.now()})
    finally:
        if card_reader is not None and card_reader.poll() is None:
            (session / "cards.stop").touch()
            try:
                card_reader.wait(timeout=8)
            except subprocess.TimeoutExpired:
                card_reader.terminate()
                card_reader.wait()
        if os.name == "nt":
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
