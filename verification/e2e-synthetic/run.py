"""端到端验收：合成素材 → 10 分钟归款 → 款库 → 商用成片导出 → 技术核验 → API 冒烟。

不联网、不用真实直播：所有输入由本脚本生成，所有输出留在本目录 run-<时间>/ 下。
用法（仓库根目录）：python verification/e2e-synthetic/run.py
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
STAMP = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
RUN = HERE / f"run-{STAMP}"
(t := RUN / "tmp").mkdir(parents=True, exist_ok=True)

os.environ.update(
    JARVIS_LIBRARY=str(RUN / "library"),
    JARVIS_WORK=str(RUN / "work"),
    JARVIS_RECORDINGS=str(RUN / "recordings"),
    JARVIS_MODEL="off",          # 规则模式：不调外部模型
    PYTHONUTF8="1",
)
sys.path.insert(0, str(ROOT))

PYTHON = sys.executable
from app import capture, cards, classify, config, library, render, windows  # noqa: E402

CHECKS: list[dict] = []
FFMPEG = str(config.FFMPEG)


def check(name: str, ok: bool, detail: str = "") -> None:
    CHECKS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:400]})
    print(("  OK   " if ok else "  FAIL ") + name + (f"  ({detail})" if detail else ""), flush=True)


def run(args, **kw):
    return subprocess.run([str(a) for a in args], capture_output=True, timeout=1800, **kw)


def make_video(path: Path, seconds: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    result = run([FFMPEG, "-y", "-v", "error",
                  "-f", "lavfi", "-i", f"testsrc2=size=720x1280:rate=30",
                  "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                  "-t", f"{seconds:.3f}", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                  "-c:a", "aac", "-shortest", path])
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf8", "replace")[-800:])


def build_session() -> dict:
    """造一场 3 分钟的"直播"：一个分段 + 两张商品卡在两个时间窗。"""
    now = dt.datetime.now().astimezone().replace(microsecond=0)
    session_id = f"{now:%Y%m%d-%H%M%S}-157738688691"
    folder = config.RECORDING_ROOT / session_id
    media = folder / "media" / "测试主播" / f"{now:%m.%d}" / f"{now:%H%M%S}"
    part = media / "part_000000.mp4"
    make_video(part, 180)
    receipt = {
        "id": "segtest0001", "status": "ready", "source": str(part),
        "raw": str(part.with_suffix(".ts")), "source_offset": 0.0, "duration": 180.0,
        "anchor": "测试主播", "room_id": "157738688691", "recovered_tail": False,
        "full_decode_check": "passed", "auto_cut": False,
    }
    (media / "part_000000.ready.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=1), encoding="utf-8")
    (folder / "session.json").write_text(json.dumps({
        "id": session_id, "room_id": "157738688691", "room_url": "https://live.douyin.com/157738688691",
        "created_at": now.isoformat(timespec="seconds"), "recording_root": str(folder / "media"),
        "track_cards": True, "segment_seconds": 1800, "status": "created",
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    # 商品卡：A 款 10–80 秒，B 款 100–170 秒；每 5 秒一次采样
    lines = []
    for start, end, sku, title, price in ((10, 80, "XY-6MZ2518", "羊绒混纺圆领针织衫", "254"),
                                          (100, 170, "XM-XPC7036", "羽绒服轻奢外套", "399")):
        for at in range(start, end + 1, 5):
            moment = (now + dt.timedelta(seconds=at)).isoformat()
            lines.append(json.dumps({"at": moment, "state": "card", "title": title, "sku": sku,
                                     "price": price}, ensure_ascii=False))
    (folder / "cards.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    build_aligned(session_id, receipt["id"])
    return {"session_id": session_id, "folder": str(folder), "segment": receipt["id"]}


def build_aligned(session_id: str, seg_id: str) -> None:
    """合成逐句 + 逐字时间码：8 秒一句、句间 2.5 秒空档，共 18 句。"""
    texts = [
        "这条羊绒衫上身真的很显瘦尺码按平时买就行",
        "点点关注福袋马上就要开了家人们别走",
        "面料是绵羊毛混纺的很软很亲肤不起球",
        "这个版型是收腰设计腰线位置特别显高",
        "下播之前再给大家说一下发货时间明天早上",
        "袖口是罗纹的穿起来不会松垮也不会勒",
        "颜色有米白和浅灰两个都很百搭日常",
        "这个版型是收腰设计腰线位置特别显高",
        "羊绒含量百分之三十保暖但是不闷汗",
        "我身高一米六五体重一百一十斤穿m码",
        "这个价格到手价二百五十四还包邮",
        "外套是九零白鹅绒填充很轻但是很暖",
        "搭配牛仔裤和半裙都好看通勤也合适",
        "欢迎新进来的朋友左上角点点关注",
        "帽子可以拆卸袖口也有防风设计",
        "尺码表在评论区置顶按胸围选不会错",
        "今天直播间下单送一个同色系的收纳袋",
        "好了今天就到这里感谢大家明天见",
    ]
    words, sentences = [], []
    cursor = 0.0
    for index, text in enumerate(texts):
        start, end = cursor, cursor + 8.0
        step = 8.0 / max(1, len(text))
        first = len(words)
        for offset, char in enumerate(text):
            words.append({"index": len(words), "text": char,
                          "start": round(start + offset * step, 3),
                          "end": round(start + (offset + 1) * step, 3)})
        sentences.append({"id": index, "start": round(start, 3), "end": round(end, 3), "text": text,
                          "word_start": first, "word_end": len(words) - 1})
        cursor = end + 2.5
    folder = config.WORK / session_id / "asr" / seg_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "aligned.json").write_text(json.dumps({
        "text": "\n".join(texts), "duration": cursor, "words": words, "sentences": sentences,
        "timestamp_method": "synthetic", "aligner_device": "n/a", "asr_device": "synthetic",
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    (folder / "source.json").write_text(json.dumps({
        "room_id": "157738688691", "anchor": "测试主播", "source": "synthetic",
    }, ensure_ascii=False), encoding="utf-8")


def main() -> int:
    started = time.monotonic()
    print("== 0. 环境 ==")
    check("ffmpeg", config.FFMPEG.is_file(), str(config.FFMPEG))
    check("ffprobe", bool(config.FFPROBE), str(config.FFPROBE))
    check("模型关闭（规则模式）", config.model_key() is None)

    print("== 1. 造一场测试直播 ==")
    session = build_session()
    check("场次已建", Path(session["folder"]).is_dir(), session["session_id"])
    segments = capture.scan(session["session_id"])
    check("封存分段入队", len(segments) == 1, f"{len(segments)} 段")

    print("== 2. 时间轴与 10 分钟窗口 ==")
    line = windows.timeline(session["session_id"])
    check("会话时间轴可算", line["end"] > 150, f"end={line['end']}s")
    rows = windows.windows(session["session_id"])
    check("窗口已切分", len(rows) >= 1, f"{len(rows)} 窗")
    blocks_total = sum(len(windows.blocks_for(w)) for w in rows)
    check("话题块已生成", blocks_total >= 10, f"{blocks_total} 块")

    print("== 3. 归款与落库（规则模式） ==")
    known = library.known_skus()
    totals = {"take": 0, "drop": 0, "idle": 0, "pending": 0}
    by_values = set()
    for window in rows:
        analysis = classify.analyze(session["session_id"], window, known)
        by_values.add(analysis["by"])
        ledger = library.save_window(session["session_id"], window, analysis,
                                     windows.window_date(session["session_id"], window), analysis["by"])
        check(f"窗口 {window['id']} 覆盖率 100%", ledger["coverage"].get("coverage", 0) == 1.0,
              json.dumps(ledger["coverage"], ensure_ascii=False))
        for kind, value in ledger["counts"].items():
            totals[kind] += value
        known = library.known_skus()
    check("四类都有产出", all(totals[k] > 0 for k in totals), json.dumps(totals, ensure_ascii=False))
    check("判定来源可区分", by_values <= {"rule"}, ",".join(sorted(by_values)))

    styles = library.styles()
    check("款库有款", len(styles) >= 2, ", ".join(s["sku"] for s in styles))
    target = next((s for s in styles if s["sku"] == "XY-6MZ2518"), None)
    check("A 款选入时长够导出", bool(target and target["take_seconds"] >= 30),
          f"{target['take_seconds'] if target else 0}s")
    idle_days = library.idle_days()
    check("废话单独留在未采用库", bool(idle_days), json.dumps(idle_days[:1], ensure_ascii=False))

    print("== 4. 商用成片导出 ==")
    take_rows = library.records(kind="take", sku="XY-6MZ2518")
    takes = [library.record(row["id"]) for row in take_rows]
    takes = [t for t in takes if not t.get("superseded_by")]
    check("选入记录可读", len(takes) >= 4, f"{len(takes)} 段")
    out_dir = config.LIBRARY / "exports" / takes[0]["date"]
    receipt = render.export(takes, "XY-6MZ2518 直播商业版 E2E", out_dir, mode="final",
                            mood="暖调电钢琴", make_package=True)
    mp4 = Path(receipt["mp4"])
    check("成片文件存在", mp4.is_file() and mp4.stat().st_size > 100_000, f"{mp4.stat().st_size/2**20:.1f} MB")
    check("分辨率 1080x1920", receipt["checks"]["width"] == 1080 and receipt["checks"]["height"] == 1920)
    check("帧数与计划一致", abs(receipt["checks"]["frames"] - receipt["checks"]["expected_frames"]) <= 1,
          f"{receipt['checks']['frames']} / {receipt['checks']['expected_frames']}")
    diff = abs(receipt["checks"]["audio_duration"] - receipt["checks"]["video_duration"])
    check("音画时长一致（<=80ms）", diff <= 0.08, f"{diff*1000:.0f}ms")
    package = Path(receipt.get("package") or "")
    check("可编辑工程已生成", package.is_file() and package.stat().st_size > 10_000,
          f"{package.name} {package.stat().st_size/2**20:.1f} MB")

    print("== 5. API 冒烟 ==")
    env = {**os.environ}
    server = subprocess.Popen([PYTHON, "-X", "utf8", "-m", "uvicorn", "app.api:app", "--host", "127.0.0.1",
                               "--port", "8797", "--no-access-log", "--log-level", "warning"],
                              cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        healthy = False
        for _ in range(80):
            try:
                with urllib.request.urlopen("http://127.0.0.1:8797/api/health", timeout=3) as response:
                    healthy = json.load(response).get("application") == "jarvis-workbench"
                if healthy:
                    break
            except Exception:  # noqa: BLE001 - 还没起来
                time.sleep(0.5)
        check("API 健康检查", healthy)
        for path, expect in (("/api/styles", list), ("/api/exports", list), ("/api/doctor", dict),
                             ("/api/sessions", list)):
            try:
                with urllib.request.urlopen("http://127.0.0.1:8797" + path, timeout=10) as response:
                    data = json.load(response)
                check("GET " + path, isinstance(data, expect), f"{type(data).__name__}")
            except Exception as exc:  # noqa: BLE001
                check("GET " + path, False, str(exc)[:120])
        try:
            with urllib.request.urlopen("http://127.0.0.1:8797/", timeout=10) as response:
                html = response.read().decode("utf-8", "replace")
            check("界面 HTML 可访问", "Jarvis 工作台" in html, f"{len(html)} bytes")
        except Exception as exc:  # noqa: BLE001
            check("界面 HTML 可访问", False, str(exc)[:120])
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()

    ok = all(row["ok"] for row in CHECKS)
    summary = {"stamp": STAMP, "ok": ok, "seconds": round(time.monotonic() - started, 1),
               "checks": CHECKS, "receipt": receipt, "session": session,
               "totals": totals, "styles": [s["sku"] for s in styles]}
    (RUN / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{'全部通过' if ok else '有失败项'}：{len(CHECKS)} 项检查，耗时 {summary['seconds']}s")
    print("证据：", RUN / "summary.json")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
