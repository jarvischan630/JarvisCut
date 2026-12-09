"""后台流水线：重启/暂停之后，把之前没处理完的素材接着处理。

顺序：补封孤儿 TS → 对已有字幕逐窗口归款。
已封的不重封，已有账本的窗口不重判。
"""
from __future__ import annotations

import threading
import time
import traceback

from . import asr, capture, classify, config, library, recover, windows
from .store import now, write

_LOCK = threading.Lock()
_STARTED = False
STATE = {"at": None, "stage": "idle", "session": None, "detail": "", "error": None,
         "sealed": 0, "transcribed": 0, "analyzed": 0, "cycles": 0}


def status() -> dict:
    return {**STATE, "running": _STARTED, "transcription": asr.active()}


def _save() -> None:
    STATE["at"] = now()
    try:
        write(config.WORK / "pipeline.json", STATE)
    except OSError:
        pass


def _ledger(session_id: str, window_id: str):
    path = config.LIBRARY / "sessions" / session_id / "ledger" / f"{window_id}.json"
    return path


def _analyze_missing(session_id: str, known: set[str]) -> int:
    """把还没有账本的窗口判掉；返回本轮判了几个窗。"""
    count = 0
    for window in windows.windows(session_id):
        if _ledger(session_id, window["id"]).is_file():
            continue
        STATE.update(stage="analyzing", detail=f"归款 {window['id']}")
        _save()
        analysis = classify.analyze(session_id, window, known)
        library.save_window(session_id, window, analysis,
                            windows.window_date(session_id, window), analysis["by"])
        known = library.known_skus()
        count += 1
        STATE["analyzed"] += 1
        _save()
    return count


def _cycle() -> None:
    with _LOCK:
        sessions = sorted(capture.list_sessions(), key=lambda s: s.get("created_at") or "", reverse=True)
        for session in sessions:
            session_id = session["id"]
            room_id = str(session.get("room_id") or "")
            STATE.update(session=session_id, error=None)
            try:
                # 1) 补封：断电/重启留下的只有 TS 的录制块
                STATE.update(stage="sealing", detail="检查未封存块")
                _save()
                sealed = recover.seal_orphans(session_id, room_id)
                if sealed:
                    STATE["sealed"] += len(sealed)

                # 已有字幕直接归款，录制与归款不等待本地识别。
                _analyze_missing(session_id, library.known_skus())
            except Exception as exc:  # noqa: BLE001 - 一个场次失败不影响下一个
                STATE.update(stage="error", error=f"{type(exc).__name__}: {exc}",
                             detail=traceback.format_exc()[-500:])
                _save()
        STATE.update(stage="idle", detail="", cycles=STATE["cycles"] + 1, session=None)
        _save()


def _loop(interval: float = 15.0) -> None:
    time.sleep(3)
    while True:
        try:
            _cycle()
        except Exception as exc:  # noqa: BLE001
            STATE.update(stage="error", error=f"{type(exc).__name__}: {exc}")
            _save()
        time.sleep(interval)


def start() -> dict:
    global _STARTED
    if _STARTED:
        return status()
    _STARTED = True
    threading.Thread(target=_loop, daemon=True, name="jarvis-pipeline").start()
    return status()


def kick() -> dict:
    """手动催一次（不阻塞）。"""
    threading.Thread(target=_cycle, daemon=True, name="jarvis-pipeline-kick").start()
    return status()
