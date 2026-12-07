"""商品卡：读 cards.jsonl，投影到录制会话时间轴。

数据来源是 Windows UI Automation 读浏览器可访问性树（tools/watch_edge_cards.ps1），
不是截图 OCR。每行形如 {at, state, title, sku, price, detail}。
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from . import config
from .capture import session_dir
from .store import read_jsonl

SKU_RE = re.compile(r"[A-Za-z]{1,10}[-_][A-Za-z0-9][A-Za-z0-9\-_]{2,35}")
PRICE_RE = re.compile(r"[¥￥]\s*([\d,]+(?:\.\d+)?)")
# 一张卡最多"有效"这么久。采样断了（采集器读不到页面、浏览器切到后台）时，
# 不能把最后一张卡一直算到下一次采样，否则十几分钟的内容会被整体错归到同一个款。
CARD_HOLD_SECONDS = 45.0


def load(session_id: str) -> list[dict]:
    path = session_dir(session_id) / "cards.jsonl"
    rows = []
    for row in read_jsonl(path):
        state = row.get("state") or "unavailable"
        title = (row.get("title") or "").strip()
        sku = (row.get("sku") or "").strip().upper()
        if not sku and title:
            match = SKU_RE.search(title)
            if match:
                sku = match.group(0).upper()
        rows.append({
            "at": row.get("at"),
            "state": state,
            "title": title,
            "sku": sku or None,
            "price": str(row.get("price") or "").strip() or None,
            "detail": row.get("detail"),
        })
    return rows


def parse_time(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        moment = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment


def cards_in(rows: list[dict], session_start: dt.datetime, offset: float) -> list[dict]:
    """把墙钟采样折算到"录制会话开始后第 offset 秒"的坐标系。"""
    start = session_start.timestamp() + offset
    out = []
    for row in rows:
        moment = parse_time(row["at"])
        if moment is None:
            continue
        at = moment.timestamp() - start
        out.append({**row, "t": round(at, 3)})
    return out


def projection(rows: list[dict], session_start: dt.datetime, offset: float, start: float, end: float) -> list[dict]:
    """窗口内的商品事件：同 sku 连续出现合并为一段。

    at_abs 是会话时间轴绝对秒；at_seconds 相对窗口起点（给界面显示用）。
    """
    base = session_start.timestamp()
    events: list[dict] = []
    for row in rows:
        moment = parse_time(row["at"])
        if moment is None or row["state"] != "card" or not row["sku"]:
            continue
        at = moment.timestamp() - base
        if at < start - 6 or at > end + 6:
            continue
        if events and events[-1]["sku"] == row["sku"] and at - events[-1]["last_abs"] <= CARD_HOLD_SECONDS:
            events[-1]["last_abs"] = round(at, 3)
            events[-1]["valid_until"] = round(at + CARD_HOLD_SECONDS, 3)
            events[-1]["last_seen_seconds"] = round(at - start, 2)
            continue
        events.append({
            "sku": row["sku"],
            "title": row["title"],
            "price": row["price"],
            "at_abs": round(at, 3),
            "last_abs": round(at, 3),
            "valid_until": round(at + CARD_HOLD_SECONDS, 3),
            "at_seconds": round(at - start, 2),
            "last_seen_seconds": round(at - start, 2),
            "state": "card",
        })
    return events


def event_start(event: dict) -> float:
    return float(event.get("at_abs", event.get("at_seconds", 0)))


def event_end(event: dict) -> float:
    """事件覆盖到的最后时刻：最后一次采样 + 有效期，而不是无限延长到下一次换款。"""
    if "valid_until" in event:
        return float(event["valid_until"])
    return float(event.get("last_abs", event.get("last_seen_seconds", event_start(event))))


def stale_gaps(events: list[dict], start: float, end: float) -> float:
    """[start,end] 里没有被任何"有效卡片"覆盖的秒数：这段不能归到任何款。"""
    if not events:
        return max(0.0, end - start)
    spans = sorted((max(start, event_start(e)), min(end, event_end(e))) for e in events)
    covered, cursor = 0.0, start
    for a, b in spans:
        if b <= cursor:
            continue
        a = max(a, cursor)
        if b > a:
            covered += b - a
            cursor = b
    return round(max(0.0, (end - start) - covered), 1)


def dominant_sku(events: list[dict], start: float, end: float) -> tuple[str | None, float]:
    """按覆盖时长挑出 [start,end] 内最主要的款；事件统一用会话绝对秒。"""
    spans: dict[str, list[tuple[float, float]]] = {}
    for event in events:
        a = max(start, event_start(event))
        b = min(end, event_end(event) + 1.0)
        if b <= a:
            b = min(end, a + 1.0)
        if b <= a:
            continue
        spans.setdefault(event["sku"], []).append((a, b))
    best, best_seconds = None, 0.0
    total = max(0.001, end - start)
    for sku, intervals in spans.items():
        intervals.sort()
        covered, cursor = 0.0, None
        for a, b in intervals:
            if cursor is None or a > cursor:
                covered += b - a
                cursor = b
            elif b > cursor:
                covered += b - cursor
                cursor = b
        if covered > best_seconds:
            best, best_seconds = sku, covered
    return best, round(best_seconds / total, 3)


def price_of(events: list[dict], sku: str | None) -> str | None:
    for event in reversed(events):
        if sku and event["sku"] == sku and event.get("price"):
            return event["price"]
    return None
