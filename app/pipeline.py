"""后台流水线：重启/暂停之后，把之前没处理完的素材接着处理。

顺序：补封孤儿 TS → 逐段转写 → 逐窗口归款。
每一步都幂等：已封的不重封、已转写的不重转、已有账本的窗口不重判。
"""
from __future__ import annotations

import threading
import time
import traceback

from . import asr, asr_order, capture, classify, config, library, recover, windows
from .store import now, write

_LOCK = threading.Lock()
_STARTED = False
STATE = {"at": None, "stage": "idle", "session": None, "detail": "", "error": None,
         "sealed": 0, "transcribed": 0, "analyzed": 0, "cycles": 0}


def status() -> dict:
    return {**STATE, "running": _STARTED, "at": STATE.get("at")}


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

                # 2) 转一段 → 立刻归款 → 再转下一段（先出能用的款，不等全部转完）
                known = library.known_skus()
                while True:
                    ranked = asr_order.pending_ranked(session_id)
                    if not ranked:
                        break
                    segment, coverage = ranked[0]
                    STATE.update(stage="transcribing",
                                 detail=f"剩 {len(ranked)} 段；先转卡覆盖 {coverage:.0f}s 的那段")
                    _save()
                    asr.transcribe_one(session_id)
                    STATE["transcribed"] += 1
                    STATE.update(stage="analyzing", detail="归款新转写的窗口")
                    _save()
                    _analyze_missing(session_id, known)
                    known = library.known_skus()

                # 3) 补齐：补封后可能出现新窗口
                _analyze_missing(session_id, known)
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
