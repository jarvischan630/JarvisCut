"""ASR 相关的辅助：按"卡片覆盖多的先转"，允许一次只转一段。

为什么：转写是最慢的一环。以前等全部段落转完才归款，用户看不到任何进展；
现在按覆盖排序、转完一段就归款，先出能用的款。
"""
from __future__ import annotations

import datetime as dt

from . import cards, capture, config, windows


def coverage_seconds(session_id: str, segment: dict) -> float:
    """这一段里，被商品卡覆盖的秒数（有货号的卡）。"""
    line = windows.timeline(session_id)
    start_ts = line.get("session_start_ts")
    if not start_ts:
        return 0.0
    start = dt.datetime.fromtimestamp(start_ts).astimezone()
    rows = cards.load(session_id)
    events = cards.projection(rows, start, segment["t0"], segment["t0"], segment["t0"] + segment["duration"])
    total = 0.0
    for event in events:
        a = max(segment["t0"], cards.event_start(event))
        b = min(segment["t0"] + segment["duration"], cards.event_end(event))
        total += max(0.0, b - a)
    return round(total, 1)


def pending_ranked(session_id: str) -> list[tuple[dict, float]]:
    """未转写的段按"卡片覆盖秒数"降序；同样覆盖时长的，长的先转。

    注意：必须用 timeline 里的段（t0 已按墙钟重算），不能用 scan() 的原始 t0，
    否则多段会话里卡片区间全部对不上，覆盖秒数会被算成 0。
    """
    line = windows.timeline(session_id)
    rows = []
    for segment in line["segments"]:
        folder = config.WORK / session_id / "asr" / segment["id"]
        if (folder / "aligned.json").is_file():
            continue
        rows.append((segment, coverage_seconds(session_id, segment)))
    rows.sort(key=lambda item: (-item[1], -item[0]["duration"]))
    return rows
