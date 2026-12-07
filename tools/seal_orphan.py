"""把中断/孤儿录制段（只有 .ts，没有 .mp4 收据）封成可用分段。

用法：
    python tools/seal_orphan.py <含 raw/part_000000.ts 的录制目录>

做三件事：remux 成 mp4 → 整片解码校验（失败则重编码一次）→ 写 ready.json 与 ingest 收据。
不删除原始 TS。
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import config  # noqa: E402
from app.store import now  # noqa: E402


def probe(path: Path) -> dict | None:
    out = subprocess.run([str(config.FFPROBE), "-v", "error", "-show_entries",
                          "format=duration:stream=codec_type", "-of", "json", str(path)],
                         capture_output=True, text=True)
    return json.loads(out.stdout) if out.returncode == 0 and out.stdout else None


def decode_ok(path: Path) -> tuple[bool, str]:
    run = subprocess.run([str(config.FFMPEG), "-v", "error", "-xerror", "-i", str(path),
                          "-f", "null", "NUL"], capture_output=True, text=True)
    return run.returncode == 0, (run.stderr or "")[-600:]


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    folder = Path(argv[1])
    raw_files = sorted((folder / "raw").glob("*.ts"), key=lambda p: p.stat().st_size, reverse=True)
    if not raw_files:
        print("没有找到 raw/*.ts")
        return 1
    raw = raw_files[0]
    mp4 = folder / (raw.stem + ".mp4")
    print(f"raw: {raw.name} {raw.stat().st_size / 2**20:.1f} MB")
    run = subprocess.run([str(config.FFMPEG), "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                          "-fflags", "+discardcorrupt", "-i", str(raw), "-map", "0:v:0", "-map", "0:a:0",
                          "-c", "copy", "-movflags", "+faststart", str(mp4)], capture_output=True, text=True)
    print("remux rc:", run.returncode, (run.stderr or "")[-300:])
    ok, err = decode_ok(mp4) if mp4.is_file() else (False, "no output")
    if not ok:
        print("重编码修复…", err[:200])
        repair = folder / (raw.stem + ".repair.mp4")
        subprocess.run([str(config.FFMPEG), "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                        "-fflags", "+discardcorrupt", "-err_detect", "ignore_err", "-i", str(raw),
                        "-map", "0:v:0", "-map", "0:a:0", "-c:v", "libx264", "-threads", "2",
                        "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-movflags", "+faststart",
                        str(repair)], capture_output=True, text=True)
        if repair.is_file():
            repair.replace(mp4)
        ok, err = decode_ok(mp4)
    data = probe(mp4) or {}
    duration = float((data.get("format") or {}).get("duration") or 0)
    session = folder.parents[3]
    room_id = ""
    try:
        room_id = str(json.loads((session / "session.json").read_text(encoding="utf-8")).get("room_id") or "")
    except (OSError, ValueError):
        pass
    record = {
        "id": hashlib.sha256(str(mp4).encode()).hexdigest()[:24],
        "status": "ready",
        "created_at": now(),
        "source": str(mp4),
        "raw": str(raw),
        "source_offset": 0.0,
        "duration": round(duration, 3),
        "anchor": folder.parent.name,
        "auto_cut": False,
        "room_id": room_id,
        "recovered_tail": True,
        "full_decode_check": "passed" if ok else "failed",
        "damaged_frame_reencoded": not ok,
    }
    (folder / (raw.stem + ".ready.json")).write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    ingest = session / "runtime" / "ingest"
    ingest.mkdir(parents=True, exist_ok=True)
    (ingest / f"{record['id']}.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"sealed: {record['id']} {duration:.1f}s decode={record['full_decode_check']}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

