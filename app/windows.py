"""时间轴与 10 分钟分析窗。

两层概念必须分开：
- 会话时间轴（session timeline）：以"录制会话开始"为 0，所有分段按 source_offset 排好，跨段连续。
- 分析窗（window）：会话时间轴上每 10 分钟一个，**不重叠**；送模型时另外附上前 CONTEXT_SECONDS 秒前文，
  前文只作上下文，不参与归判，保证"每句只有一个去处"。
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from . import config
from .capture import scan, session_dir
from .store import read

BLOCK_END = re.compile(r"[。！？!?…]$")


def _segment_start(path: str) -> dt.datetime | None:
    """从录制目录名还原这段收流开始时间。

    liveclip 的真实命名是 <anchor>/<MM.DD>/<YYYY-MM-DD_HH-MM-SS_ffffff>；
    早期/合成目录是 <anchor>/<MM.DD>/<HHMMSS>。两种都认。
    """
    parts = Path(path).parts
    zone = dt.datetime.now().astimezone().tzinfo
    for index in range(len(parts) - 1, 1, -1):
        name = parts[index]
        full = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})_(\d{2})-(\d{2})-(\d{2})(?:_\d+)?", name)
        if full:
            year, month, day, hour, minute, second = (int(x) for x in full.groups())
            try:
                return dt.datetime(year, month, day, hour, minute, second, tzinfo=zone)
            except ValueError:
                return None
        if re.fullmatch(r"\d{6}", name) and re.fullmatch(r"\d{1,2}\.\d{1,2}", parts[index - 1]):
            month, day = parts[index - 1].split(".")
            try:
                return dt.datetime(dt.date.today().year, int(month), int(day),
                                   int(name[:2]), int(name[2:4]), int(name[4:]), tzinfo=zone)
            except ValueError:
                return None
    return None


def aligned_path(segment: dict) -> Path | None:
    candidates = []
    session_id = segment.get("session_id")
    if session_id:
        candidates.append(config.WORK / session_id / "asr" / segment["id"] / "aligned.json")
    candidates.append(Path(segment["source"]).parent / "识别" / Path(segment["source"]).stem / "aligned.json")
    for path in candidates:
        if path.is_file():
            return path
    return None


def aligned(segment: dict) -> dict | None:
    """逐句和可用的逐字时间码。"""
    path = aligned_path(segment)
    return read(path) if path is not None else None


def timeline(session_id: str, *, cached: dict | None = None) -> dict:
    meta = cached if cached is not None else (read(session_dir(session_id) / "session.json", {}) or {})
    fallback = dt.datetime.fromisoformat(meta["created_at"]) if meta.get("created_at") else dt.datetime.now().astimezone()
    segments = []
    for segment in (cached["segments"] if cached is not None else scan(session_id)):
        block_start = _segment_start(segment["source"]) or fallback
        start = block_start + dt.timedelta(seconds=segment["t0"])
        segments.append({**segment, "wall_start": start.isoformat(), "wall_start_ts": start.timestamp()})
    # 每次重连从新的录制目录和偏移零开始，再统一换算成场次时间轴。
    if segments:
        segments.sort(key=lambda s: s["wall_start_ts"])
        base = min(s["wall_start_ts"] for s in segments)
        for segment in segments:
            segment["t0"] = round(segment["wall_start_ts"] - base, 3)
    end = max((s["t0"] + s["duration"] for s in segments), default=0.0)
    start_ts = None
    if segments:
        first = min(segments, key=lambda s: s["t0"])
        start_ts = first["wall_start_ts"] - first["t0"]
    return {
        "session_id": session_id,
        "session_start_ts": start_ts,
        "session_start": (dt.datetime.fromtimestamp(start_ts).astimezone().isoformat() if start_ts else None),
        "end": round(end, 3),
        "segments": segments,
    }


def _abs(segment: dict, local: float) -> float:
    return round(segment["t0"] + local, 3)


def sentences(segment: dict, data: dict | None = None) -> list[dict]:
    data = data if data is not None else aligned(segment)
    if not data:
        return []
    out = []
    for index, row in enumerate(data.get("sentences") or []):
        text = (row.get("text") or "").strip()
        if not text:
            continue
        out.append({
            "seg_id": segment["id"],
            "source": segment["source"],
            "n": index,
            "start": round(float(row.get("start") or 0), 3),
            "end": round(float(row.get("end") or 0), 3),
            "abs_start": _abs(segment, float(row.get("start") or 0)),
            "abs_end": _abs(segment, float(row.get("end") or 0)),
            "text": text,
        })
    return out


def words(segment: dict, data: dict | None = None) -> list[dict]:
    data = data if data is not None else aligned(segment)
    return list((data or {}).get("words") or [])


def build_blocks(window_sentences: list[dict]) -> list[dict]:
    """把连续句子聚成 12–90 秒的话题块：静音断块、标点断块、超长强切。"""
    blocks: list[dict] = []
    current: list[dict] = []

    def flush() -> None:
        nonlocal current
        if not current:
            return
        blocks.append({
            "id": f"b{len(blocks) + 1:03d}",
            "start": current[0].get("abs_start", current[0]["start"]),
            "end": current[-1].get("abs_end", current[-1]["end"]),
            "text": "".join(row["text"] for row in current),
            "sentences": current,
        })
        current = []

    for row in window_sentences:
        row_start = row.get("abs_start", row["start"])
        row_end = row.get("abs_end", row["end"])
        if current:
            gap = row_start - current[-1].get("abs_end", current[-1]["end"])
            span = row_end - current[0].get("abs_start", current[0]["start"])
            if gap >= config.SILENCE_GAP or span > config.BLOCK_MAX_SECONDS:
                flush()
        current.append(row)
        span = current[-1].get("abs_end", current[-1]["end"]) - current[0].get("abs_start", current[0]["start"])
        if span >= config.BLOCK_MIN_SECONDS and BLOCK_END.search(current[-1]["text"]):
            flush()
    flush()
    # 太碎的块并入相邻块，避免一两个语气词单独成块
    merged: list[dict] = []
    for block in blocks:
        if merged and (block["end"] - block["start"]) < 2.0:
            merged[-1]["sentences"].extend(block["sentences"])
            merged[-1]["end"] = block["end"]
            merged[-1]["text"] += block["text"]
        else:
            merged.append(block)
    for index, block in enumerate(merged, 1):
        block["id"] = f"b{index:03d}"
    return merged


def windows(session_id: str) -> list[dict]:
    """会话时间轴上切 10 分钟窗口；窗口不重叠，句子只归一个窗口。"""
    line = timeline(session_id)
    out: list[dict] = []
    legacy_count = 0
    for segment in line["segments"]:
        data = aligned(segment)
        if not data:
            continue
        rows = [row for row in sentences(segment, data) if row["abs_end"] > row["abs_start"]]
        seg_start, seg_end = segment["t0"], segment["t0"] + segment["duration"]
        cursor = seg_start
        segment_window = 0
        while cursor < seg_end - 1e-6:
            end = min(cursor + config.WINDOW_SECONDS, seg_end)
            inside = [row for row in rows if row["abs_start"] >= cursor - 0.05 and row["abs_start"] < end - 0.02]
            if inside:
                if data.get("provider") == "jianying_srt":
                    window_id = f"srt-{segment['id']}-{segment_window:02d}"
                else:
                    legacy_count += 1
                    window_id = f"w{legacy_count:04d}"
                out.append({
                    "id": window_id,
                    "segment_id": segment["id"],
                    "segment_source": segment["source"],
                    "segment_seq": segment["seq"],
                    "start": round(cursor, 3),
                    "end": round(end, 3),
                    "context_start": round(max(seg_start, cursor - config.CONTEXT_SECONDS), 3),
                    "sentences": inside,
                    "text": "".join(row["text"] for row in inside),
                })
            cursor = end
            segment_window += 1
    return out


def window_date(session_id: str, window: dict) -> str:
    line = timeline(session_id)
    start_ts = line.get("session_start_ts")
    if start_ts:
        return dt.datetime.fromtimestamp(start_ts + window["start"]).strftime("%Y-%m-%d")
    return dt.date.today().isoformat()


def blocks_for(window: dict) -> list[dict]:
    return build_blocks(window["sentences"])


def coverage(blocks: list[dict], verdicts: dict[str, str]) -> dict:
    """每个块都必须有归宿；覆盖率不是 100% 就说明流水线有漏。"""
    counts = {"take": 0, "drop": 0, "idle": 0, "pending": 0, "missing": 0}
    for block in blocks:
        verdict = verdicts.get(block["id"])
        if verdict in counts:
            counts[verdict] += 1
        else:
            counts["missing"] += 1
    total = len(blocks)
    covered = total - counts["missing"]
    return {"blocks": total, **counts, "coverage": round(covered / total, 4) if total else 1.0}
