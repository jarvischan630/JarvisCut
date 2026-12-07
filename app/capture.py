"""场次：开录 / 停录 / 状态 / 已封存分段扫描。"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from . import config
from .store import now, read, safe_name, uid, write

_SAMPLES: dict[str, tuple[float, int]] = {}
_LIVE_CACHE: dict[str, tuple[float, dict]] = {}
_STATUS_CACHE: dict[tuple[str, bool], tuple[float, dict]] = {}
CACHE_TTL = 2.0
LOG = logging.getLogger(__name__)


def parse_room(url: str) -> str:
    """接受 https://live.douyin.com/<数字> 或含 live_web_rid 的搜索直播链接。"""
    url = (url or "").strip()
    match = re.match(r"^https?://live\.douyin\.com/(\d{4,})/?$", url)
    if match:
        return match.group(1)
    match = re.search(r"[?&]live_web_rid=(\d{4,})", url)
    if match:
        return match.group(1)
    match = re.match(r"^(\d{4,})$", url)
    if match:
        return match.group(1)
    raise ValueError("请粘贴抖音直播间链接，例如 https://live.douyin.com/123456789")


def _local_dir(session_id: str) -> Path:
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-\d{4,}", session_id or ""):
        raise ValueError("场次编号无效")
    return config.SESSION_ROOT / session_id


def session_dir(session_id: str) -> Path:
    local = _local_dir(session_id)
    return local if (local / "session.json").is_file() else config.RECORDING_ROOT / session_id


def media_dir(session_id: str) -> Path:
    folder = session_dir(session_id)
    meta = read(folder / "session.json", {}) or {}
    return Path(meta["recording_root"]) if meta.get("recording_root") else folder / "media"


def _index_root() -> Path:
    return config.WORK / "recording-index"


def cached_status(session_id: str) -> dict:
    local = _local_dir(session_id)
    cached = read(_index_root() / f"{session_id}.json", {}) or {}
    meta = read(local / "session.json", {}) or {}
    if not cached and not meta:
        return {"id": session_id, "status": "missing", "segments": []}
    return {"segments": [], "segment_count": 0, "sealed_seconds": 0, **meta, **cached}


def list_sessions() -> list[dict]:
    """网页和队列只读项目盘索引。录制盘不可用时仍可浏览已有场次。"""
    found = {path.name for path in config.SESSION_ROOT.glob("*") if (path / "session.json").is_file()}
    found.update(path.stem for path in _index_root().glob("*.json"))
    return [cached_status(session_id) for session_id in sorted(found, reverse=True)]


def refresh_index(*, external: bool) -> None:
    from . import cards

    roots = ((config.SESSION_ROOT, config.RECORDING_ROOT) if external else (config.SESSION_ROOT,))
    included = set()
    for root in roots:
        for path in sorted(root.glob("*"), reverse=True):
            meta = read(path / "session.json")
            if not meta or meta["id"] in included:
                continue
            session_id = meta["id"]
            media = Path(meta.get("recording_root") or path / "media")
            uses_external = config.RECORDING_ROOT != config.SESSION_ROOT and (
                root == config.RECORDING_ROOT or media.is_relative_to(config.RECORDING_ROOT))
            if uses_external != external:
                continue
            included.add(session_id)
            cached = cached_status(session_id)
            if cached.get("status") == "sealed" and cached.get("indexed_at", 0) > time.time() - 300:
                continue
            try:
                data = status(session_id)
                if data["status"] == "missing" or (not data["segments"] and cached.get("segments")):
                    continue
                card_rows = cards.load(session_id)
                skus = {row["sku"]: {"price": row.get("price"), "title": row.get("title")}
                        for row in card_rows if row["state"] == "card" and row["sku"]}
                write(_index_root() / f"{session_id}.json",
                      {**data, "cards": {"lines": len(card_rows), "skus": skus}, "indexed_at": time.time()})
            except (OSError, ValueError):
                LOG.exception("刷新场次索引失败 %s", session_id)


def start_indexing() -> None:
    def loop(external: bool) -> None:
        while True:
            try:
                refresh_index(external=external)
            except OSError:
                LOG.exception("刷新录制索引失败")
            time.sleep(10)

    for external in ((False,) if config.RECORDING_ROOT == config.SESSION_ROOT else (False, True)):
        threading.Thread(target=loop, args=(external,), daemon=True).start()


def create(url: str, track_cards: bool = True, *, segment_minutes: int | None = None) -> dict:
    config.ensure_dirs()
    room_id = parse_room(url)
    stamp = dt.datetime.now()
    session_id = f"{stamp:%Y%m%d-%H%M%S}-{room_id}"
    folder = _local_dir(session_id)
    meta = {
        "id": session_id,
        "room_id": room_id,
        "room_url": f"https://live.douyin.com/{room_id}",
        "created_at": now(),
        "recording_root": str(config.RECORDING_ROOT / session_id / "media"),
        "track_cards": bool(track_cards),
        "segment_seconds": segment_minutes * 60 if segment_minutes is not None else config.SEGMENT_SECONDS,
        "status": "created",
    }
    write(folder / "session.json", meta)
    (folder / "logs").mkdir(parents=True, exist_ok=True)
    (folder / "runtime").mkdir(parents=True, exist_ok=True)
    return cached_status(session_id)


def load(session_id: str) -> dict:
    meta = read(session_dir(session_id) / "session.json")
    if not meta:
        raise KeyError("找不到这个场次")
    return meta


def start(session_id: str) -> dict:
    folder = session_dir(session_id)
    meta = load(session_id)
    (folder / "runtime").mkdir(parents=True, exist_ok=True)
    (folder / "logs").mkdir(parents=True, exist_ok=True)
    # 双击/连点会同时进来两次：整个"检查+拉起"必须串行，否则会起两个 worker（各自还带一个卡片采集器）。
    guard = _start_lock(folder)
    with guard:
        if not guard.acquired:
            return status(session_id)
        worker = read(folder / "worker.json", {}) or {}
        pid = worker.get("pid")
        if worker.get("status") in ("running", "starting") and pid and _alive(pid):
            return status(session_id)
        state = monitor_state(session_id)
        if state.get("status") in ("recording", "waiting") and _alive(state.get("pid") or 0):
            return status(session_id)
        media_dir(session_id).mkdir(parents=True, exist_ok=True)
        for name in ("STOP",):
            (folder / "runtime" / name).unlink(missing_ok=True)
        job = {
            "room_id": meta["room_id"],
            "room_url": meta["room_url"],
            "recording_root": meta["recording_root"],
            "segment_seconds": meta["segment_seconds"],
            "track_cards": meta["track_cards"],
            "recorder_project": str(config.YOUTUBE_PARTNER),
            "card_reader": str(config.CARD_READER),
            "powershell": str(config.POWERSHELL),
        }
        job_path = folder / "job.json"
        write(job_path, job)
        log = (folder / "logs" / "launcher.log").open("ab")
        try:
            child = subprocess.Popen([str(config.RECORDER_PYTHON), "-X", "utf8",
                                      str(Path(__file__).with_name("capture_worker.py")), str(job_path)],
                                     cwd=str(config.YOUTUBE_PARTNER), stdin=subprocess.DEVNULL,
                                     stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW)
        finally:
            log.close()
        write(folder / "launcher.json", {"pid": child.pid, "at": now()})
        write(folder / "worker.json", {"pid": child.pid, "status": "starting", "started_at": now()})
    return status(session_id)


class _start_lock:
    """Windows 文件锁：同一场次只允许一个启动者。

    msvcrt 的 LK_LOCK 只重试 10 次就抛错；这里改成非阻塞重试，拿不到就认输，
    让调用方直接返回现状，绝不在"已有人在启动"时再拉起第二个 worker。
    """

    def __init__(self, folder: Path, wait: float = 15.0):
        self.path = folder / "runtime" / ".start.lock"
        self.wait = wait
        self.handle = None
        self.acquired = False

    def __enter__(self):
        import msvcrt
        import time as _time
        self.handle = self.path.open("a+b")
        deadline = _time.monotonic() + self.wait
        while True:
            try:
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
                self.acquired = True
                return self
            except OSError:
                if _time.monotonic() >= deadline:
                    return self
                _time.sleep(0.15)

    def __exit__(self, *_):
        import msvcrt
        if self.acquired:
            try:
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        self.handle.close()
        return False


def monitor_state(session_id: str) -> dict:
    """liveclip 自己写的运行状态：这才是"有没有真的在收流"的权威。"""
    runtime = session_dir(session_id) / "runtime"
    for path in sorted(runtime.glob("monitor_*.json")):
        if path.name.endswith("_sealing.json"):
            continue
        data = read(path, {})
        if data:
            return data
    return {}


_SCAN_CACHE: dict[str, tuple[float, list]] = {}
_TOTAL_CACHE: dict[str, tuple[float, int]] = {}
_IMAGE_CACHE: dict[str, tuple[float, float | None, tuple | None]] = {}


def _disk_usage(media: Path) -> tuple[int, float | None, tuple[Path, float, int] | None]:
    """全树统计。E 盘慢的时候这一步要几十秒，所以只给后台刷新线程用，绝不放进请求路径。"""
    total, latest, newest = 0, None, None
    if not media.is_dir():
        return 0, None, None
    for root, _dirs, files in os.walk(media):
        for name in files:
            path = Path(root) / name
            try:
                stat = path.stat()
            except OSError:
                continue
            total += stat.st_size
            if latest is None or stat.st_mtime > latest:
                latest = stat.st_mtime
            if name.endswith((".ts", ".flv")) and (newest is None or stat.st_mtime > newest[1]):
                newest = (path, stat.st_mtime, stat.st_size)
    return total, latest, newest


def _latest_raw(recording_dir: str | None) -> tuple[Path, float, int] | None:
    """只看当前录制目录的 raw/*.ts：一次浅 glob，毫秒级。"""
    if not recording_dir:
        return None
    raw = Path(recording_dir) / "raw"
    newest = None
    try:
        for path in raw.glob("*.ts"):
            try:
                stat = path.stat()
            except OSError:
                continue
            if newest is None or stat.st_mtime > newest[1]:
                newest = (path, stat.st_mtime, stat.st_size)
    except OSError:
        return None
    return newest


def _refresh_total(session_id: str, media: Path) -> None:
    """后台把整棵录制树的字节数算出来，下一次请求直接用。"""
    try:
        total, latest, newest = _disk_usage(media)
        _TOTAL_CACHE[session_id] = (time.time(), total)
        _IMAGE_CACHE[session_id] = (time.time(), latest, newest)
    except OSError:
        pass


def _last_card(folder: Path) -> dict | None:
    """cards.jsonl 里最后一张有货号的卡（实时信号，别拿它当"正在讲"）。"""
    path = folder / "cards.jsonl"
    if not path.is_file():
        return None
    try:
        with path.open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - 20000))
            tail = handle.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(tail):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("state") != "card" or not row.get("sku"):
            continue
        age = None
        if row.get("at"):
            try:
                age = round(time.time() - dt.datetime.fromisoformat(row["at"]).timestamp(), 1)
            except ValueError:
                age = None
        return {"sku": row["sku"], "title": row.get("title"), "price": row.get("price"), "age": age,
                "at": row.get("at")}
    return None


def _card_switches(folder: Path, limit: int = 5) -> list[dict]:
    """最近几次换款（卡片货号变化），给界面做时间线。"""
    path = folder / "cards.jsonl"
    if not path.is_file():
        return []
    try:
        with path.open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - 200000))
            lines = handle.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines[-2000:]:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("state") == "card" and row.get("sku"):
            rows.append(row)
    out, previous = [], None
    for row in rows:
        if previous and row["sku"] != previous["sku"]:
            out.append({"at": (row.get("at") or "")[11:19], "from": previous["sku"], "to": row["sku"],
                        "from_price": previous.get("price"), "to_price": row.get("price")})
        previous = row
    return out[-limit:]


def _card_status(folder: Path) -> dict:
    """卡片采集器的当前状态：正常 / 找不到页面 / 面板收起，用来解释"为什么没识别到"。"""
    path = folder / "cards.jsonl"
    if not path.is_file():
        return {"state": "none", "detail": "还没有卡片采样", "age": None}
    try:
        with path.open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - 8000))
            lines = [line for line in handle.read().decode("utf-8", "replace").splitlines() if line.strip()]
        row = json.loads(lines[-1])
    except (OSError, ValueError):
        return {"state": "none", "detail": "读不到卡片日志", "age": None}
    age = None
    if row.get("at"):
        try:
            age = round(time.time() - dt.datetime.fromisoformat(row["at"]).timestamp(), 1)
        except ValueError:
            age = None
    detail = row.get("detail") or ""
    if row.get("state") == "card":
        detail = f"{row.get('sku') or ''} ¥{row.get('price') or ''}".strip()
    return {"state": row.get("state") or "unknown", "detail": detail, "age": age,
            "sku": row.get("sku")}


def live(session_id: str) -> dict:
    """录制遥测：字节增长率、最近写入、当前文件，用来回答"到底在不在录"。"""
    cached = _LIVE_CACHE.get(session_id)
    if cached and time.time() - cached[0] < CACHE_TTL:
        return cached[1]
    folder = session_dir(session_id)
    moment = time.time()
    state = monitor_state(session_id)
    newest = _latest_raw(state.get("session"))
    cached_total = _TOTAL_CACHE.get(session_id)
    total = int(state.get("bytes") or (cached_total[1] if cached_total else 0))
    latest = newest[1] if newest else (_IMAGE_CACHE.get(session_id, (0, None, None))[1])
    # 只在后台索引更新录制遥测。
    if state and (not cached_total or moment - cached_total[0] > 60):
        _refresh_total(session_id, media_dir(session_id))
    previous = _SAMPLES.get(session_id)
    _SAMPLES[session_id] = (moment, total)
    delta = total - previous[1] if previous else 0
    span = moment - previous[0] if previous else 0
    updated_age = None
    if state.get("updated_at"):
        try:
            updated_age = round(moment - dt.datetime.fromisoformat(state["updated_at"]).timestamp(), 1)
        except ValueError:
            updated_age = None
    started, elapsed = None, None
    if state.get("session"):
        block = read(Path(state["session"]) / "session.json", {}) or {}
        started = block.get("started_at")
    if not started and state.get("session"):
        # 录到一半时 session.json 可能还没写；先用目录名里的时间兜底。
        match = re.search(r"(\d{4})-(\d{2})-(\d{2})_(\d{2})-(\d{2})-(\d{2})", str(state["session"]))
        if match:
            year, month, day, hour, minute, second = (int(x) for x in match.groups())
            try:
                started = dt.datetime(year, month, day, hour, minute, second,
                                      tzinfo=dt.datetime.now().astimezone().tzinfo).isoformat()
            except ValueError:
                started = None
    if started:
        try:
            elapsed = round(moment - dt.datetime.fromisoformat(started).timestamp())
        except ValueError:
            elapsed = None
    payload = {
        "monitor": state.get("status"),
        "monitor_message": state.get("message"),
        "monitor_bytes": state.get("bytes"),
        "closed_segments": state.get("closed_segments"),
        "ffmpeg_pid": state.get("ffmpeg_pid"),
        "ffmpeg_alive": _alive(state.get("ffmpeg_pid") or 0) if state.get("ffmpeg_pid") else None,
        "updated_age": updated_age,
        "recording_dir": state.get("session"),
        "recording_started_at": started,
        "elapsed": elapsed,
        "disk_bytes": total,
        "disk_mb": round(total / 2**20, 2),
        "delta_bytes": max(0, delta),
        "delta_mb": round(max(0, delta) / 2**20, 2),
        "delta_span": round(span, 1),
        "rate_mbps": round(max(0, delta) * 8 / 1e6 / span, 2) if span > 0.5 else None,
        "last_write_age": round(moment - latest, 1) if latest else None,
        "current_file": newest[0].name if newest else None,
        "current_file_mb": round(newest[2] / 2**20, 2) if newest else None,
        "current_card": _last_card(folder),
        "card_status": _card_status(folder),
        "switches": _card_switches(folder),
    }
    _LIVE_CACHE[session_id] = (time.time(), payload)
    return payload


def stop(session_id: str) -> dict:
    folder = session_dir(session_id)
    (folder / "runtime").mkdir(parents=True, exist_ok=True)
    (folder / "runtime" / "STOP").write_text("stop and seal tail", encoding="utf-8")
    _STATUS_CACHE.pop((session_id, True), None)
    _STATUS_CACHE.pop((session_id, False), None)
    return status(session_id)


def _alive(pid: int) -> bool:
    """用 Win32 API 判断进程存活：比每次 tasklist 快两个数量级，也不会被代码页坑。"""
    if not pid:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() != 87  # 87 = invalid parameter，进程不存在
        try:
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    except OSError:
        return False


def status(session_id: str, with_live: bool = True) -> dict:
    key = (session_id, with_live)
    cached = _STATUS_CACHE.get(key)
    if cached and time.time() - cached[0] < CACHE_TTL:
        return cached[1]
    folder = session_dir(session_id)
    meta = read(folder / "session.json", {}) or {"id": session_id, "status": "missing"}
    worker = read(folder / "worker.json", {}) or {}
    if worker.get("status") in ("running", "starting") and not _alive(worker.get("pid") or 0):
        worker = {**worker, "status": "error", "error": worker.get("error") or "录制进程已退出；已封存的分段仍保留。"}
    segments = scan(session_id)
    cards = (folder / "cards.jsonl")
    info = live(session_id) if with_live else {}
    meta.update(
        worker=worker,
        live=info,
        segments=segments,
        segment_count=len(segments),
        sealed_seconds=round(sum(s["duration"] for s in segments), 2),
        cards_lines=sum(1 for _ in cards.open(encoding="utf-8", errors="replace")) if cards.is_file() else 0,
        recording_root=meta.get("recording_root"),
        log=str(folder / "logs"),
    )
    monitor = info.get("monitor")
    worker_active = worker.get("status") in ("running", "starting")
    if worker_active and (monitor == "stopped" or (folder / "runtime" / "STOP").is_file()):
        meta["status"] = "sealing"
    elif monitor in ("recording", "waiting", "sealing") and info.get("ffmpeg_alive") is not False:
        meta["status"] = monitor
    elif worker_active:
        meta["status"] = "recording"
    elif segments:
        meta["status"] = "sealed"
    _STATUS_CACHE[key] = (time.time(), meta)
    return meta


def scan(session_id: str, fresh: bool = False) -> list[dict]:
    """已通过完整解码校验的封存段，按录制顺序返回。E 盘慢，所以读目录带 3 秒缓存。"""
    cached = _SCAN_CACHE.get(session_id)
    if cached and not fresh and time.time() - cached[0] < 3:
        return cached[1]
    media = media_dir(session_id)
    rows = []
    if not media.is_dir():
        return rows
    for receipt in sorted(media.glob("**/*.ready.json")):
        info = read(receipt, {})
        if not info or info.get("full_decode_check") != "passed":
            continue
        source = Path(info.get("source") or "")
        if not source.is_file():
            continue
        rows.append({
            "id": info.get("id") or receipt.stem,
            "session_id": session_id,
            "source": str(source),
            "raw": info.get("raw"),
            "duration": float(info.get("duration") or 0),
            "t0": float(info.get("source_offset") or 0),
            "anchor": info.get("anchor"),
            "room_id": str(info.get("room_id") or ""),
            "recovered_tail": bool(info.get("recovered_tail")),
            "receipt": str(receipt),
        })
    rows.sort(key=lambda r: (r["t0"], r["source"]))
    for index, row in enumerate(rows):
        row["seq"] = index
    _SCAN_CACHE[session_id] = (time.time(), rows)
    return rows
