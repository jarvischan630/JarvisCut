"""款库与未采用库：款 × 日期目录、记录落盘、索引与账本。

铁律：每个块都有归宿（take/drop/idle/pending），改判只追加，不覆盖历史。
"""
from __future__ import annotations

import hashlib
import re
import threading
from pathlib import Path

from . import config
from .store import append_jsonl, now, read, read_jsonl, safe_name, write

KIND_DIR = {"take": "takes", "drop": "drops", "pending": "pending"}
_LOCK = threading.RLock()
_CACHE = {"mtime": None, "rows": []}


def sentence_key(item: dict, sentence: dict) -> str:
    return f"{item['id']}:{sentence['n']}"


def _styles_root() -> Path:
    return config.LIBRARY / "styles"


def _idle_root() -> Path:
    return config.LIBRARY / "idle"


def _index_path() -> Path:
    return config.LIBRARY / "index.jsonl"


def index() -> list[dict]:
    path = _index_path()
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return []
    with _LOCK:
        if _CACHE["mtime"] != mtime:
            _CACHE["rows"] = read_jsonl(path)
            _CACHE["mtime"] = mtime
        return _CACHE["rows"]


def latest() -> list[dict]:
    """索引是 append-only 的；同一条记录被重判/改判后只认最后一条。"""
    seen, out = set(), []
    for row in reversed(index()):
        if row.get("id") in seen:
            continue
        seen.add(row["id"])
        out.append(row)
    out.reverse()
    return out


def known_skus() -> set[str]:
    skus = set()
    root = _styles_root()
    if root.is_dir():
        for child in root.iterdir():
            if child.is_dir() and not child.name.startswith("_"):
                skus.add(child.name)
    for row in latest():
        if row.get("sku"):
            skus.add(row["sku"])
    return skus


def ensure_style(sku: str, title: str = "", price: str | None = None, date: str = "") -> dict:
    if not sku:
        raise ValueError("缺款号")
    folder = _styles_root() / sku
    path = folder / "style.json"
    style = read(path) or {"sku": sku, "name": title or sku, "aliases": [], "price_track": [],
                           "first_date": date, "last_date": date, "status": "active"}
    changed = False
    if title and len(title) > len(style.get("name") or "") and title != sku:
        # 卡片标题通常更完整，保留最长的那个作展示名
        style["name"] = title
        changed = True
    if title and title not in style.setdefault("aliases", []) and title != style.get("name"):
        style["aliases"].append(title)
        changed = True
    if price:
        track = style.setdefault("price_track", [])
        if not any(row.get("price") == price and row.get("date") == date for row in track):
            track.append({"date": date, "price": price})
            style["price_track"] = track[-12:]
            changed = True
    if date:
        if not style.get("first_date") or date < style["first_date"]:
            style["first_date"], changed = date, True
        if not style.get("last_date") or date > style["last_date"]:
            style["last_date"], changed = date, True
    if changed or not path.is_file():
        style["updated_at"] = now()
        write(path, style)
    return style


def _record_id(kind: str, sku: str | None, date: str, block: dict) -> str:
    """按"哪一段的哪几句"定 id：同一块重判只会改结论，不会多出一条。"""
    first = block["sentences"][0]["n"]
    last = block["sentences"][-1]["n"]
    key = f"{date}|{block['sentences'][0]['seg_id']}|{first}-{last}"
    return "seg-" + hashlib.sha256(key.encode()).hexdigest()[:12]


def _version_path(folder: Path, record_id: str) -> Path:
    path = folder / f"{record_id}.json"
    if not path.is_file():
        return path
    number = 2
    while True:
        candidate = folder / f"{record_id}.v{number}.json"
        if not candidate.is_file():
            return candidate
        number += 1


def _target(kind: str, sku: str | None, date: str, subtype: str | None) -> Path:
    if kind == "idle":
        folder = _idle_root() / date / safe_name(subtype or "闲聊", 12)
    else:
        base = sku if sku else ("_unresolved" if kind == "pending" else "_unassigned")
        folder = _styles_root() / base / date / KIND_DIR[kind]
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def save_window(session_id: str, window: dict, analysis: dict, date: str, by: str) -> dict:
    """把一个窗口的判定落成记录 + 账本。重复运行不会产生重复记录。"""
    written = {"take": 0, "drop": 0, "idle": 0, "pending": 0, "skipped": 0}
    existing = {row["id"]: row.get("kind") for row in latest()}
    events = analysis.get("events") or []
    for block in analysis["blocks"]:
        kind = block["verdict"]
        sku = (block.get("sku") or "").upper() or None
        subtype = block.get("subtype") or ("闲聊" if kind == "idle" else None)
        record_id = _record_id(kind, sku, date, block)
        if existing.get(record_id) == kind:
            written["skipped"] += 1
            continue
        first, last = block["sentences"][0], block["sentences"][-1]
        card_note = next((f"{e['sku']} @{e['at_seconds']}s" for e in events
                          if e["sku"] == sku), None) if sku else None
        record = {
            "id": record_id,
            "kind": kind,
            "sku": sku,
            "subtype": subtype,
            "date": date,
            "session_id": session_id,
            "window_id": window["id"],
            "seg_id": first["seg_id"],
            "source": first["source"],
            "in_s": first["abs_start"],
            "out_s": last["abs_end"],
            "local_in": first["start"],
            "local_out": last["end"],
            "duration": round(last["abs_end"] - first["abs_start"], 3),
            "text": block["text"],
            "reason": block.get("reason") or "",
            "selling_points": block.get("selling_points") or [],
            "confidence": block.get("confidence") or 0,
            "card_evidence": card_note,
            "by": by,
            "sentences": [{"n": row["n"], "start": row["start"], "end": row["end"], "text": row["text"]}
                          for row in block["sentences"]],
            "created_at": now(),
        }
        if sku:
            title = next((e.get("title") for e in events if e["sku"] == sku and e.get("title")), "")
            price = next((e.get("price") for e in events if e["sku"] == sku and e.get("price")), None)
            record["style_name"] = title or sku
            record["price"] = price
            ensure_style(sku, title or "", price, date)
        folder = _target(kind, sku, date, subtype)
        path = _version_path(folder, record_id)
        write(path, record)
        append_jsonl(_index_path(), {
            "id": record_id, "kind": kind, "sku": sku, "date": date, "session_id": session_id,
            "window_id": window["id"], "duration": record["duration"], "text": record["text"][:120],
            "source": record["source"], "in_s": record["in_s"], "out_s": record["out_s"],
            "path": str(path), "at": record["created_at"], "by": by,
        })
        written[kind] += 1
    ledger = {
        "session_id": session_id,
        "window_id": window["id"],
        "window_start": window["start"],
        "window_end": window["end"],
        "date": date,
        "by": by,
        "blocks": len(analysis["blocks"]),
        "counts": {kind: sum(1 for b in analysis["blocks"] if b["verdict"] == kind)
                   for kind in ("take", "drop", "idle", "pending")},
        "coverage": analysis["coverage"],
        "written": written,
        "at": now(),
    }
    ledger_dir = config.LIBRARY / "sessions" / session_id / "ledger"
    write(ledger_dir / f"{window['id']}.json", ledger)
    return ledger


def scoped_rows(session_ids: list[str] | None = None) -> list[dict]:
    rows = latest()
    if session_ids is None:
        return rows
    selected = set(session_ids)
    return [row for row in rows if row.get("session_id") in selected]


def records(kind: str | None = None, sku: str | None = None, date: str | None = None,
            session_id: str | None = None, limit: int | None = 500,
            session_ids: list[str] | None = None) -> list[dict]:
    rows = []
    for row in reversed(scoped_rows(session_ids)):
        if kind and row.get("kind") != kind:
            continue
        if sku and row.get("sku") != sku:
            continue
        if date and row.get("date") != date:
            continue
        if session_id and row.get("session_id") != session_id:
            continue
        rows.append(row)
        if limit is not None and len(rows) >= limit:
            break
    return rows


def record(record_id: str) -> dict:
    row = next((r for r in reversed(latest()) if r["id"] == record_id), None)
    if not row:
        raise KeyError("找不到这条记录")
    data = read(Path(row["path"]))
    if not data:
        raise KeyError("记录文件缺失")
    return data


def style_detail(sku: str, session_ids: list[str] | None = None) -> dict:
    style = read(_styles_root() / sku / "style.json") or {"sku": sku, "name": sku}
    rows = [row for row in scoped_rows(session_ids) if row.get("sku") == sku]
    by_date: dict[str, list[dict]] = {}
    for row in rows:
        key = (row["date"], row["session_id"] if session_ids is not None else "")
        by_date.setdefault(key, []).append(row)
    dates = []
    for date, session_id in sorted(by_date, reverse=True):
        items = by_date[date, session_id]
        dates.append({
            "date": date,
            "session_id": session_id,
            "take": sum(1 for r in items if r["kind"] == "take"),
            "drop": sum(1 for r in items if r["kind"] == "drop"),
            "pending": sum(1 for r in items if r["kind"] == "pending"),
            "take_seconds": round(sum(r["duration"] for r in items if r["kind"] == "take"), 2),
            "records": items,
        })
    return {"style": style, "dates": dates}


def styles(session_ids: list[str] | None = None) -> list[dict]:
    root = _styles_root()
    merged: dict[str, dict] = {}
    if root.is_dir():
        for child in root.iterdir():
            if not child.is_dir():
                continue
            style = read(child / "style.json") or {"sku": child.name, "name": child.name}
            merged[child.name] = style
    for row in scoped_rows(session_ids):
        sku = row.get("sku")
        if not sku:
            continue
        entry = merged.setdefault(sku, {"sku": sku, "name": sku, "aliases": []})
        entry["_take_seconds"] = round(entry.get("_take_seconds", 0) + (row["duration"] if row["kind"] == "take" else 0), 2)
        entry["_take"] = entry.get("_take", 0) + (1 if row["kind"] == "take" else 0)
        entry["_pending"] = entry.get("_pending", 0) + (1 if row["kind"] == "pending" else 0)
        entry["_drop"] = entry.get("_drop", 0) + (1 if row["kind"] == "drop" else 0)
        entry.setdefault("_days", set()).add(row["date"])
    out = []
    for sku, style in merged.items():
        if sku.startswith("_"):
            continue
        days = sorted(style.pop("_days", set()), reverse=True)
        if session_ids is not None and not days:
            continue
        out.append({**style, "days": days, "take_seconds": style.get("_take_seconds", 0),
                    "takes": style.get("_take", 0), "pending": style.get("_pending", 0),
                    "drops": style.get("_drop", 0),
                    "ready_seconds_at_speed": round(style.get("_take_seconds", 0) / config.SPEED, 1)})
    out.sort(key=lambda r: (-r["take_seconds"], r["sku"]))
    return out


def idle_days() -> list[dict]:
    root = _idle_root()
    out = []
    if not root.is_dir():
        return out
    for day in sorted((p for p in root.iterdir() if p.is_dir()), reverse=True):
        counts = {}
        for sub in day.iterdir():
            if sub.is_dir():
                counts[sub.name] = len(list(sub.glob("*.json")))
        total = sum(counts.values())
        if total:
            out.append({"date": day.name, "total": total, "subtypes": counts})
    return out


def idle_records(date: str | None = None, subtype: str | None = None) -> list[dict]:
    rows = [r for r in latest() if r["kind"] == "idle"]
    if date:
        rows = [r for r in rows if r["date"] == date]
    out = []
    for row in rows:
        data = read(Path(row["path"])) or {}
        if subtype and data.get("subtype") != subtype:
            continue
        out.append(data)
    return sorted(out, key=lambda r: r["in_s"])


def commercial_receipts(sku: str | None = None):
    for path in (config.LIBRARY / "exports").glob("*/*.receipt.json"):
        receipt = read(path, {}) or {}
        if (receipt.get("mode") == "final" and receipt.get("verified_at")
                and (sku is None or receipt.get("sku") == sku)
                and receipt.get("mp4") and (path.parent / Path(receipt["mp4"]).name).is_file()):
            yield receipt


def readiness(session_ids: list[str] | None = None) -> list[dict]:
    """每个款离"能出成片"还差什么。透明化，不用人去猜。"""
    grouped: dict[str, dict] = {}
    for row in scoped_rows(session_ids):
        sku = row.get("sku")
        if not sku:
            continue
        item = grouped.setdefault(sku, {"sku": sku, "take_seconds": 0.0, "takes": 0, "drops": 0,
                                        "pending": 0, "dates": set()})
        item["dates"].add(row["date"])
        if row["kind"] == "take":
            item["takes"] += 1
            item["take_seconds"] += float(row.get("duration") or 0)
        elif row["kind"] == "pending":
            item["pending"] += 1
        elif row["kind"] == "drop":
            item["drops"] += 1
    exported = {}
    for receipt in commercial_receipts():
        if session_ids is not None and not any(
            set(session_ids).intersection(Path(shot["source"]).parts)
            or shot.get("session_id") in session_ids
            for shot in receipt.get("shots", [])
        ):
            continue
        sku = receipt.get("sku")
        if sku:
            exported.setdefault(sku, []).append({"title": receipt.get("title"), "seconds": receipt.get("seconds"),
                                                 "mp4": receipt.get("mp4")})
    out = []
    for sku, item in grouped.items():
        ready = round(item["take_seconds"] / config.SPEED, 1)
        blockers = []
        if item["takes"] == 0:
            blockers.append("还没有选入片段：缺卡片证据，或口播没被归到这个货号")
        elif ready < config.TARGET_MIN:
            blockers.append(f"选入 {ready:.0f} 秒，离 {config.TARGET_MIN:.0f}–{config.TARGET_MAX:.0f} 秒还差 "
                            f"{max(0.0, config.TARGET_MIN - ready):.0f} 秒")
        if item["pending"]:
            blockers.append(f"{item['pending']} 段待核（卡片/口播冲突或缺证据），确认前不能进成片")
        if ready < config.EXPORT_MIN:
            blockers.append(f"低于最小导出时长 {config.EXPORT_MIN:.0f} 秒，现在点导出会被拒绝")
        done = exported.get(sku, [])
        out.append({
            "sku": sku,
            "ready_seconds": ready,
            "takes": item["takes"],
            "drops": item["drops"],
            "pending": item["pending"],
            "days": sorted(item["dates"], reverse=True),
            "can_export": ready >= config.EXPORT_MIN,
            "exported": done,
            "blockers": blockers,
        })
    out.sort(key=lambda r: (-r["ready_seconds"], r["sku"]))
    return out


def ledgers(session_id: str) -> list[dict]:
    folder = config.LIBRARY / "sessions" / session_id / "ledger"
    if not folder.is_dir():
        return []
    return [read(path) for path in sorted(folder.glob("*.json"))]
