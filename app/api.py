"""本机 HTTP API + 静态界面。单端口、单实例、只监听回环地址。"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import re
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from random import SystemRandom
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from . import asr, capture, classify, config, editing, export_archive, library, pipeline, render, windows
from .store import now, read, safe_name, seconds_to_tc, uid, write

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, title="Jarvis 工作台")
JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()


class SessionIn(BaseModel):
    url: str
    track_cards: bool = True
    segment_minutes: int | None = Field(default=None, ge=1, strict=True)


class AnalyzeIn(BaseModel):
    force: bool = False


class SubtitleIn(BaseModel):
    srt: str = Field(min_length=1, max_length=2_000_000)


class VerdictIn(BaseModel):
    kind: str = Field(pattern="^(take|drop|idle|pending)$")
    sku: str | None = None
    subtype: str | None = None
    reason: str = ""


class ExportIn(BaseModel):
    sku: str
    mode: str = Field(default="final", pattern="^(draft|final)$")
    mood: str | None = None
    max_seconds: float = config.TARGET_MAX
    style: str = Field(default="classic", pattern="^(classic|official)$")
    review_id: str | None = None
    session_ids: list[str] | None = None


class ReviewIn(BaseModel):
    sku: str
    style: str = Field(default="classic", pattern="^(classic|official)$")
    model: str = Field(default="compare", pattern="^(deepseek|luna|compare)$")
    session_id: str | None = None
    session_ids: list[str] | None = None
    selected: list[str] = Field(default_factory=list)
    selection_mode: str = Field(default="prefer", pattern="^(only|prefer)$")
    short: bool = False
    export: bool = True


def _job(kind: str, target: str, work) -> dict:
    job_id = uid("j-")
    entry = {"id": job_id, "kind": kind, "target": target, "status": "running", "started_at": now(),
             "stage": "准备", "progress": 0, "detail": "", "lines": [], "result": None, "error": None}

    def log(line: str) -> None:
        entry["lines"].append(f"{now()}  {line}")
        entry["lines"] = entry["lines"][-400:]
        write(config.WORK / "jobs" / f"{job_id}.json", entry)

    def report(stage: str, percent: int, detail: str = "") -> None:
        entry["stage"] = stage
        entry["progress"] = int(percent)
        entry["detail"] = detail
        write(config.WORK / "jobs" / f"{job_id}.json", entry)

    def runner() -> None:
        try:
            entry["result"] = work(log, report)
            if kind == "transcribe" and entry["result"].get("status") == "stopped":
                entry.update(status="stopped", stage="已停止")
            else:
                entry.update(status="done", stage="完成", progress=100)
        except Exception as exc:  # noqa: BLE001 - 失败必须原样可见
            entry["error"] = f"{type(exc).__name__}: {exc}"
            entry["status"] = "error"
            entry["stage"] = "失败"
            entry["lines"].append(traceback.format_exc()[-3000:])
        finally:
            entry["ended_at"] = now()
            write(config.WORK / "jobs" / f"{job_id}.json", entry)

    with _LOCK:
        JOBS[job_id] = entry
    write(config.WORK / "jobs" / f"{job_id}.json", entry)
    threading.Thread(target=runner, daemon=True).start()
    return entry


@app.on_event("startup")
def _startup() -> None:
    config.ensure_dirs()
    capture.start_indexing()
    export_archive.start()
    # 上一次进程被杀时留下的 running 任务：标成中断，别让它永远显示"正在处理"。
    folder = config.WORK / "jobs"
    if folder.is_dir():
        for path in folder.glob("*.json"):
            row = read(path)
            if row and row.get("status") == "running":
                row["status"] = "interrupted"
                row["stage"] = "中断"
                row["error"] = "后端重启/进程被杀，任务中断；可重新点导出"
                row["ended_at"] = now()
                write(path, row)
    # 重启后接着干：补封 + 转写 + 归款都不依赖本次会话是否手动点过。
    pipeline.start()


# ---------- 基础 ----------
@app.get("/api/health")
def health() -> dict:
    return {"application": "jarvis-workbench", "version": "0.1.0", "at": now(),
            "library": str(config.LIBRARY), "recordings": str(config.RECORDING_ROOT),
            "default_segment_minutes": config.SEGMENT_SECONDS / 60,
            "export_archive": str(config.EXPORT_ARCHIVE)}


@app.get("/api/pipeline")
def pipeline_status() -> dict:
    return pipeline.status()


@app.post("/api/pipeline/kick")
def pipeline_kick() -> dict:
    return pipeline.kick()


@app.get("/api/doctor")
def doctor() -> dict:
    return config.doctor()


@app.get("/api/jobs/{job_id}")
def job(job_id: str) -> dict:
    entry = JOBS.get(job_id)
    if entry is None:
        entry = read(config.WORK / "jobs" / f"{job_id}.json")
    if not entry:
        raise HTTPException(404, "任务不存在")
    return entry


def _can_dismiss_job(entry: dict) -> bool:
    return entry.get("kind") in {"export", "review"} and entry.get("status") in {"error", "interrupted"}


@app.post("/api/jobs/{job_id}/dismiss")
def dismiss_job(job_id: str) -> dict:
    if not re.fullmatch(r"j-[a-f0-9]{12}", job_id):
        raise HTTPException(404, "任务不存在")
    path = config.WORK / "jobs" / f"{job_id}.json"
    with _LOCK:
        entry = read(path)
        if not entry:
            raise HTTPException(404, "任务不存在")
        if not _can_dismiss_job(entry):
            raise HTTPException(409, "只能移除失败或已中断的导出任务")
        if not entry.get("dismissed_at"):
            entry["dismissed_at"] = now()
            write(path, entry)
        if job_id in JOBS:
            JOBS[job_id]["dismissed_at"] = entry["dismissed_at"]
    return {"id": job_id, "dismissed_at": entry["dismissed_at"]}


@app.get("/api/jobs")
def jobs() -> list:
    with _LOCK:
        merged = JOBS.copy()
    folder = config.WORK / "jobs"
    if folder.is_dir():
        for path in folder.glob("*.json"):
            row = read(path)
            if row and row.get("id"):
                merged.setdefault(row["id"], row)
    rows = [{"id": e["id"], "kind": e.get("kind"), "target": e.get("target"), "status": e.get("status"),
             "stage": e.get("stage"), "progress": e.get("progress"), "detail": e.get("detail"),
             "started_at": e.get("started_at"), "ended_at": e.get("ended_at"),
             "result": e.get("result"), "error": e.get("error"), "can_dismiss": _can_dismiss_job(e)}
            for e in merged.values() if not e.get("dismissed_at")]
    rows.sort(key=lambda r: r.get("started_at") or "", reverse=True)
    return rows[:30]


# ---------- 场次与录制 ----------
@app.get("/api/sessions")
def sessions() -> list:
    return capture.list_sessions()


@app.post("/api/sessions")
def create_session(body: SessionIn) -> dict:
    try:
        return capture.create(body.url, body.track_cards, segment_minutes=body.segment_minutes)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/sessions/{session_id}")
def session_detail(session_id: str) -> dict:
    try:
        data = capture.cached_status(session_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if data["status"] == "missing":
        raise HTTPException(404, "场次尚未入索引")
    line = windows.timeline(session_id, cached=data)
    data["timeline"] = {"end": line["end"], "session_start": line["session_start"],
                        "segments": [
                            {**{k: s[k] for k in ("id", "seq", "t0", "duration", "wall_start", "source")},
                             "has_subtitles": windows.aligned_path(s) is not None}
                            for s in line["segments"]
                        ]}
    data["asr"] = asr.status(session_id, data["segments"])
    data["ledger"] = library.ledgers(session_id)
    data["cards"] = data.get("cards") or {"lines": 0, "skus": {}}
    return data


def _card_summary(session_id: str) -> dict:
    return capture.cached_status(session_id).get("cards") or {"lines": 0, "skus": {}}


@app.get("/api/sessions/{session_id}/live")
def session_live(session_id: str) -> dict:
    """轻量轮询：只回录制遥测，不读分段树、不扫商品卡全文。"""
    try:
        data = capture.cached_status(session_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"id": data.get("id"), "status": data.get("status"), "worker": data.get("worker"),
            "live": data.get("live"), "segment_count": data.get("segment_count", 0),
            "sealed_seconds": data.get("sealed_seconds", 0)}


@app.post("/api/sessions/{session_id}/capture-window")
def open_capture_window(session_id: str) -> dict:
    """开一个专用 Edge 窗口跑直播间：只有"独立窗口 + 前台标签"才能读到商品面板。"""
    meta = capture.load(session_id)
    room = str(meta.get("room_id") or "")
    if not room:
        raise HTTPException(400, "这个场次没有 room_id")
    url = f"https://live.douyin.com/?live_web_rid={room}"
    edge = shutil.which("msedge") or shutil.which("chrome")
    if not edge:
        for candidate in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                          r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                          r"C:\Program Files\Google\Chrome\Application\chrome.exe"):
            if Path(candidate).is_file():
                edge = candidate
                break
    if not edge:
        raise HTTPException(400, "找不到 Edge/Chrome 可执行文件")
    subprocess.Popen([edge, f"--app={url}", "--new-window"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"ok": True, "browser": edge, "url": url,
            "hint": "窗口已打开；请在这个窗口里点开右侧商品面板，采集器就能读到"}


@app.post("/api/sessions/{session_id}/record/start")
def record_start(session_id: str) -> dict:
    try:
        return capture.start(session_id)
    except (KeyError, ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/sessions/{session_id}/record/stop")
def record_stop(session_id: str) -> dict:
    try:
        return capture.stop(session_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


# ---------- 转写 ----------
@app.post("/api/sessions/{session_id}/transcribe")
def transcribe(session_id: str) -> dict:
    if not capture.scan(session_id):
        raise HTTPException(400, "还没有已封存的分段，先录制或等它封段")

    def work(log, report):
        todo = asr.pending(session_id)
        log(f"待转写 {len(todo)} 段")
        result = asr.transcribe_all(session_id)
        log(f"转写{'已停止' if result['status'] == 'stopped' else '完成'}：{result['done']}/{result['total']}")
        return result

    return _job("transcribe", session_id, work)


@app.post("/api/sessions/{session_id}/transcribe/{task_id}/stop")
def stop_transcription(session_id: str, task_id: str) -> dict:
    if not asr.stop(session_id, task_id):
        raise HTTPException(409, "这项转写已结束，请刷新状态")
    return {"status": "stopping"}


@app.post("/api/sessions/{session_id}/segments/{segment_id}/subtitles")
def import_subtitles(session_id: str, segment_id: str, body: SubtitleIn) -> dict:
    segment = next((item for item in capture.scan(session_id) if item["id"] == segment_id), None)
    if segment is None:
        raise HTTPException(404, "本场找不到这个已封存分段")
    try:
        count = asr.import_srt(session_id, segment, body.srt)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(409, str(exc)) from exc
    pipeline.kick()
    return {"sentences": count}


@app.get("/api/sessions/{session_id}/asr-status")
def asr_status(session_id: str) -> dict:
    current = asr.status(session_id)
    return {**current, "pending": current["total"] - current["done"]}


# ---------- 10 分钟窗口与归款 ----------
@app.get("/api/sessions/{session_id}/windows")
def windows_preview(session_id: str) -> dict:
    line = windows.timeline(session_id, cached=capture.cached_status(session_id))
    rows = windows.windows(session_id)
    preview = []
    for window in rows:
        blocks = windows.blocks_for(window)
        preview.append({"id": window["id"], "start": window["start"], "end": window["end"],
                        "sentences": len(window["sentences"]), "blocks": len(blocks),
                        "text": window["text"][:120]})
    return {"end": line["end"], "windows": preview, "count": len(preview)}


@app.post("/api/sessions/{session_id}/analyze")
def analyze(session_id: str, body: AnalyzeIn) -> dict:
    def work(log, report):
        known = library.known_skus()
        rows = windows.windows(session_id)
        if not rows:
            raise RuntimeError("没有可分析的窗口：先完成转写")
        log(f"窗口 {len(rows)} 个，已知款 {len(known)} 个")
        total = {"take": 0, "drop": 0, "idle": 0, "pending": 0}
        bad = []
        for index, window in enumerate(rows, 1):
            date = windows.window_date(session_id, window)
            analysis = classify.analyze(session_id, window, known)
            ledger = library.save_window(session_id, window, analysis, date, analysis["by"])
            for key in total:
                total[key] += ledger["counts"].get(key, 0)
            if analysis["coverage"].get("coverage", 1) < 1:
                bad.append({"window": window["id"], "coverage": analysis["coverage"]})
            log(f"{window['id']} {seconds_to_tc(window['start'])}–{seconds_to_tc(window['end'])} "
                f"{ledger['counts']} by={analysis['by']}")
        if bad:
            raise RuntimeError(f"有 {len(bad)} 个窗口覆盖率不足 100%：{bad[:3]}")
        return {"windows": len(rows), "records": total, "known_skus": len(known)}

    return _job("analyze", session_id, work)


@app.get("/api/sessions/{session_id}/ledger")
def ledger(session_id: str) -> dict:
    rows = library.ledgers(session_id)
    totals = {"take": 0, "drop": 0, "idle": 0, "pending": 0, "blocks": 0}
    for row in rows:
        totals["blocks"] += row.get("blocks", 0)
        for kind, value in (row.get("counts") or {}).items():
            totals[kind] = totals.get(kind, 0) + value
    return {"session_id": session_id, "windows": len(rows), "totals": totals, "rows": rows}


# ---------- 款库 / 未采用库 ----------
@app.get("/api/library/scenes")
def library_scenes() -> list:
    scenes = []
    for scene in capture.list_sessions():
        if not scene.get("room_id") or not (scene["segments"] or scene["status"] == "recording"):
            continue
        anchors = [seg.get("anchor") for seg in scene["segments"]]
        anchor = next((name for name in reversed(anchors) if name and not re.fullmatch(r"[\d./\- ]+", name)), None)
        scenes.append({"id": scene["id"], "room_id": scene["room_id"], "anchor": anchor,
                       "started_at": scene.get("created_at") or scene["id"], "status": scene["status"]})
    return scenes


def _session_scope(session_id: str | None, session_ids: list[str] | None) -> list[str] | None:
    if session_ids is None:
        return [session_id] if session_id else None
    if session_id or not session_ids:
        raise HTTPException(400, "请明确选择一个或多个直播场次")
    rooms = set()
    for scene in session_ids:
        try:
            meta = capture.cached_status(scene)
        except ValueError as exc:
            raise HTTPException(400, "场次编号无效") from exc
        if not meta.get("room_id"):
            raise HTTPException(404, "找不到所选直播场次")
        rooms.add(meta["room_id"])
    if len(rooms) > 1:
        raise HTTPException(400, "跨场混剪只允许选择同一直播间的场次")
    return list(dict.fromkeys(session_ids))


@app.get("/api/styles")
def styles(session_id: str | None = None, session_ids: list[str] | None = Query(default=None)) -> list:
    scope = _session_scope(session_id, session_ids)
    rows = library.styles(scope)
    reasons = {row["sku"]: row for row in library.readiness(scope)}
    for row in rows:
        info = reasons.get(row["sku"]) or {}
        row["blockers"] = info.get("blockers", [])
        row["can_export"] = info.get("can_export", False)
        row["exported"] = info.get("exported", [])
    if scope:
        known = {row["sku"] for row in rows}
        cards = {sku: info for scene in reversed(scope) for sku, info in
                 (_card_summary(scene).get("skus") or {}).items()}
        for sku, info in cards.items():
            if sku in known:
                continue
            rows.append({"sku": sku, "name": (info or {}).get("title") or sku, "aliases": [],
                         "price_track": [{"date": "", "price": (info or {}).get("price")}],
                         "days": [], "take_seconds": 0, "takes": 0, "pending": 0, "drops": 0,
                         "ready_seconds_at_speed": 0, "can_export": False, "exported": [],
                         "blockers": ["只看到商品卡，还没封段/分析：这段素材还没进归款"]})
    return rows


@app.get("/api/readiness")
def readiness(session_id: str | None = None, session_ids: list[str] | None = Query(default=None)) -> dict:
    scope = _session_scope(session_id, session_ids)
    rows = library.readiness(scope)
    known = {row["sku"] for row in rows}
    if scope:
        cards = {sku for scene in scope for sku in (_card_summary(scene).get("skus") or {})}
        for sku in sorted(cards):
            if sku in known:
                continue
            rows.append({"sku": sku, "ready_seconds": 0, "takes": 0, "drops": 0, "pending": 0, "days": [],
                         "can_export": False, "exported": [],
                         "blockers": ["只看到商品卡，还没封段/分析：这段素材还没进归款"]})
    segments = 0
    for scene in scope or []:
        try:
            segments += capture.cached_status(scene).get("segment_count", 0)
        except (KeyError, ValueError):
            continue
    return {"styles": rows,
            "summary": {
                "styles": len(rows),
                "exportable": sum(1 for r in rows if r["can_export"]),
                "exported": sum(1 for r in rows if r["exported"]),
                "blocked": sum(1 for r in rows if r["blockers"] and not r["exported"]),
                "sealed_segments": segments,
            }}


@app.get("/api/styles/{sku}")
def style(sku: str, session_ids: list[str] | None = Query(default=None)) -> dict:
    try:
        return library.style_detail(sku, _session_scope(None, session_ids))
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.get("/api/styles/{sku}/sentences")
def style_sentences(sku: str, session_ids: list[str] = Query()) -> dict:
    scope = _session_scope(None, session_ids)
    try:
        return {"sentences": editing.sentence_list(sku, scope)}
    except editing.ReviewError as exc:
        return {"sentences": [], "reason": str(exc)}


@app.get("/api/records")
def records(kind: str | None = None, sku: str | None = None, date: str | None = None,
            session_id: str | None = None, limit: int = 300) -> list:
    rows = library.records(kind=kind, sku=sku, date=date, session_id=session_id, limit=limit)
    for row in rows:
        row["tc"] = f"{seconds_to_tc(row['in_s'])}–{seconds_to_tc(row['out_s'])}"
    return rows


@app.get("/api/records/{record_id}")
def record(record_id: str) -> dict:
    try:
        data = library.record(record_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    data["clip"] = f"/api/clips/{record_id}.mp4"
    return data


@app.post("/api/records/{record_id}/verdict")
def set_verdict(record_id: str, body: VerdictIn) -> dict:
    try:
        old = library.record(record_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    sku = (body.sku or old.get("sku") or "").upper() or None
    if body.kind == old["kind"] and sku == old.get("sku"):
        raise HTTPException(400, "结论没有变化")
    new = {**old, "kind": body.kind, "sku": sku, "subtype": body.subtype or old.get("subtype"),
           "reason": body.reason or "人工改判", "by": "human", "supersedes": old["id"], "created_at": now()}
    folder = library._target(new["kind"], sku, new["date"], new.get("subtype"))
    path = library._version_path(folder, old["id"])
    write(path, new)
    library.append_jsonl(library._index_path(), {
        "id": old["id"], "kind": new["kind"], "sku": sku, "date": new["date"],
        "session_id": new["session_id"], "window_id": new["window_id"], "duration": new["duration"],
        "text": new["text"][:120], "source": new["source"], "in_s": new["in_s"], "out_s": new["out_s"],
        "path": str(path), "at": new["created_at"], "by": "human",
    })
    if sku:
        library.ensure_style(sku, new.get("style_name") or "", new.get("price"), new["date"])
    return new


@app.get("/api/idle")
def idle(date: str | None = None) -> dict:
    return {"days": library.idle_days(), "records": library.idle_records(date)}


# ---------- 片段播放 ----------
def _clip_cache(record: dict, preview: bool = True) -> Path:
    key = hashlib.sha256(f"{record['id']}:{record.get('in_s')}:{record.get('out_s')}:{preview}".encode()).hexdigest()[:16]
    out = config.WORK / "clips" / f"{key}.mp4"
    if out.is_file() and out.stat().st_size > 1000:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    start = float(record["local_in"])
    duration = max(0.4, float(record["local_out"]) - start)
    scale = "scale=540:960:flags=bicubic" if preview else "scale=1080:1920:flags=bicubic"
    render.run([config.FFMPEG, "-y", "-v", "error", "-threads", "2",
                "-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", record["source"],
                "-vf", f"fps=30,{scale},setsar=1", "-c:v", "libx264", "-threads", "2",
                "-preset", "veryfast", "-crf", "27", "-c:a", "aac", "-b:a", "96k",
                "-movflags", "+faststart", out])
    return out


@app.get("/api/clips/{record_id}.mp4")
def clip(record_id: str):
    try:
        record = library.record(record_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    path = _clip_cache(record)
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "no-store"})


# ---------- 导出 ----------
def _compose_takes(sku: str, max_seconds: float, session_ids: list[str] | None = None) -> list[dict]:
    rows = library.records(kind="take", sku=sku, limit=200, session_ids=session_ids)
    seen, takes = set(), []
    for row in rows:
        if row["id"].endswith("-h") or row["id"] in seen:
            continue
        data = library.record(row["id"])
        if data.get("superseded_by"):
            continue
        takes.append(data)
    takes.sort(key=lambda r: (r["date"], r["session_id"], r["in_s"]))
    picked, projected = [], 0.0
    for take in takes:
        seconds = (float(take["out_s"]) - float(take["in_s"])) / config.SPEED
        if projected + seconds > min(max_seconds, config.EXPORT_MAX):
            continue
        picked.append(take)
        projected += seconds
    if projected < config.EXPORT_MIN:
        raise RuntimeError(f"这款可用素材只有 {projected:.1f} 秒（1.2 倍后），低于 {config.EXPORT_MIN:.0f} 秒，先补素材")
    return picked


def _render_approved(sku, style, review_id, mood, report):
    review, takes = editing.approved(review_id, sku, style)
    date = takes[0]["date"]
    title = f"{takes[0].get('style_name') or sku} {review_id} 商业版"
    chosen = review["plan"].get("mood")
    if mood is None:
        mood = chosen if isinstance(chosen, str) and chosen in render.music.MOODS else "暖调电钢琴"
    return render.export(takes, title, config.LIBRARY / "exports" / date, mood=mood,
                         style=style, review_id=review_id, short=bool(review.get("short")), report=report)


@app.post("/api/reviews")
def create_review(body: ReviewIn) -> dict:
    options = {}
    try:
        if body.session_ids is None:
            if body.selected or body.selection_mode == "only" or body.short:
                raise editing.ReviewError("手动选句和短版需要先选择直播场次")
            candidates, sources = editing.snapshot(body.sku, body.session_id)
        else:
            scope = _session_scope(body.session_id, body.session_ids)
            candidates, sources = editing.scoped_candidates(body.sku, scope, body.selected, body.selection_mode)
            options = {"session_ids": scope, "short": body.short}
        if not candidates:
            raise editing.ReviewError("这款还没有可审的完整原句")
    except editing.ReviewError as exc:
        raise HTTPException(409, str(exc)) from exc
    models = list(editing.MODELS) if body.model == "compare" else [body.model]
    if len(models) == 2:
        SystemRandom().shuffle(models)
    batch = uid("r-")
    assignments = [(f"{batch}-{label}", model) for label, model in zip("AB", models)]

    def work(log, report):
        report("同款定剪", 10, f"{len(candidates)} 条原句 · {len(models)} 个版本")
        with ThreadPoolExecutor(len(models)) as pool:
            futures = [pool.submit(editing.decide, review_id, body.sku, body.style, model, candidates, sources, **options)
                       for review_id, model in assignments]
            reviews = [future.result() for future in futures]
        for index, review in enumerate(reviews):
            label = review["id"][-1]
            log(f"版本 {label} · {review['status']}" + (f" · {review['reason']}" if review.get("reason") else ""))
            if review["status"] != "approved" or not body.export:
                continue

            def render_progress(stage, percent, detail, index=index, label=label):
                report(stage, 40 + round((index + percent / 100) * 59 / len(reviews)),
                       f"版本 {label} · {detail}")

            try:
                _render_approved(body.sku, body.style, review["id"], None, render_progress)
            except (RuntimeError, OSError) as exc:
                log(f"版本 {label} · 商业导出失败 · {exc}")
                review["export_error"] = str(exc)
                write(editing.review_path(review["id"]), review)
        return {"review_ids": [review_id for review_id, _ in assignments]}

    return _job("review", body.sku, work)


@app.get("/api/reviews")
def list_reviews(sku: str | None = None, reveal: bool = False,
                 session_ids: list[str] | None = Query(default=None)) -> list:
    scope = _session_scope(None, session_ids)
    rows = []
    for path in (config.LIBRARY / "reviews").glob("r-????????????-[AB].json"):
        row = read(path, {}) or {}
        if not row or (sku and row["sku"] != sku):
            continue
        if scope is not None and not set(row.get("session_ids") or [row.get("session_id")]).issubset(scope):
            continue
        if not reveal:
            row = {key: row[key] for key in ("id", "sku", "style", "session_id", "status", "started_at",
                  "ended_at", "reason", "input_sentences", "export_error") if key in row}
        else:
            if row.get("usage") and row.get("standard_usd") is None:
                row["standard_usd"] = editing._standard_cost(row["model"], row["usage"], row["started_at"])
            for index, shot in enumerate(row.get("selections") or []):
                shot["url"] = f"/api/reviews/{row['id']}/shots/{index}.mp4"
        rows.append(row)
    return sorted(rows, key=lambda row: (row["started_at"], row["id"]), reverse=True)


@app.get("/api/reviews/{review_id}/shots/{shot_index}.mp4")
def review_shot(review_id: str, shot_index: int):
    try:
        meta = read(editing.review_path(review_id), {}) or {}
        _, takes = editing.approved(review_id, meta.get("sku"), meta.get("style"))
        if not 0 <= shot_index < len(takes):
            raise HTTPException(404, "找不到这条原声")
        take = takes[shot_index]
        take = {**take, "id": f"{review_id}-{shot_index}",
                "in_s": take["local_in"], "out_s": take["local_out"]}
        path = _clip_cache(take)
    except editing.ReviewError as exc:
        raise HTTPException(409, str(exc)) from exc
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "no-store"})


@app.post("/api/exports")
def export_plan(body: ExportIn) -> dict:
    if body.mode == "final":
        try:
            editing.approved(body.review_id, body.sku, body.style)
        except editing.ReviewError as exc:
            raise HTTPException(409, str(exc)) from exc
        return _job("export", body.sku,
                    lambda log, report: _render_approved(body.sku, body.style, body.review_id, body.mood, report))
    try:
        takes = _compose_takes(body.sku, body.max_seconds, _session_scope(None, body.session_ids))
    except RuntimeError as exc:
        raise HTTPException(400, str(exc)) from exc
    date = takes[0]["date"]
    title = f"{body.sku} 直播审片稿 {date}"
    return _job("export", body.sku, lambda log, report: render.export(
        takes, title, config.LIBRARY / "exports" / date, mode="draft", make_package=False, report=report))


@app.get("/api/exports")
def exports() -> list:
    root = config.LIBRARY / "exports"
    rows = []
    if root.is_dir():
        for path in sorted(root.glob("*/*.receipt.json"), reverse=True):
            receipt = read(path, {}) or {}
            mp4_name = Path(receipt.get("mp4") or "").name
            base = f"/api/exports/file/{path.parent.name}/"
            links = {}
            for name in ("cover", "package"):
                asset = receipt.get(name)
                if asset and (path.parent / Path(asset).name).is_file():
                    links[f"{name}_url"] = base + quote(Path(asset).name)
            archive = export_archive.status(path) if receipt.get("mode") == "final" else None
            rows.append({**receipt, **links, "exists": (path.parent / mp4_name).is_file(), "url": base + quote(mp4_name),
                         "archive": archive})
    return rows


@app.get("/api/exports/file/{date}/{name}")
def export_file(date: str, name: str):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date) or "/" in name or "\\" in name:
        raise HTTPException(400, "路径无效")
    path = config.LIBRARY / "exports" / date / name
    if not path.is_file():
        raise HTTPException(404, "文件不存在")
    media_type = {".mp4": "video/mp4", ".jpg": "image/jpeg"}.get(path.suffix, "application/octet-stream")
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "no-store"})


# ---------- 界面 ----------
@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    return HTMLResponse((config.STATIC / "index.html").read_text(encoding="utf-8"))


@app.get("/ui/{name}")
def ui(name: str):
    allowed = {"app.js", "style.css"}
    if name not in allowed:
        raise HTTPException(404)
    path = config.STATIC / name
    media = "text/javascript" if name.endswith(".js") else "text/css"
    return FileResponse(path, media_type=f"{media}; charset=utf-8",
                        headers={"Cache-Control": "no-store"})
