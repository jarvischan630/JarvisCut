"""在听写工坊环境里做逐句转写 + 强制对齐（子进程）。

stdin 收一个 JSON job：
{"source","out_dir","recorder_project","asr_home","ffmpeg","aligner_dir","room_id","anchor","offset","capture"}
stdout 输出一行 JSON 结果。所有失败都原样抛出，不伪装成功。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def main() -> int:
    job = json.loads(sys.stdin.read() or "{}")
    source = Path(job["source"])
    out_dir = Path(job["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    recorder = Path(job["recorder_project"])
    asr_home = Path(job["asr_home"])
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    sys.path.insert(0, str(recorder))
    sys.path.insert(0, str(asr_home))

    import backend  # noqa: E402  听写工坊
    import model_store  # noqa: E402
    from liveclip.speech import Speech  # noqa: E402

    config = {
        "asr_home": str(asr_home),
        "aligner_dir": job.get("aligner_dir") or "models/aligner",
        "ffmpeg": job.get("ffmpeg"),
    }
    model_store.ensure_model = lambda *_: asr_home / "models" / "balanced"
    backend.ROOT = out_dir
    meta = {
        "room_id": str(job.get("room_id") or ""),
        "anchor": job.get("anchor") or "",
        "source": str(source),
        "edit_media": str(source),
        "source_offset": float(job.get("offset") or 0),
        "capture": job.get("capture") or "",
        "analyzed_at": job.get("at") or "",
    }
    (out_dir / "source.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    worker = Speech(config)
    try:
        worker.asr = backend.Transcriber("balanced", "Chinese")
        result = worker.analyze(source, out_dir, standalone=True)
    finally:
        worker.close()
    payload = {
        "ok": True,
        "out_dir": str(out_dir),
        "duration": float(result.get("duration") or 0),
        "sentences": len(result.get("sentences") or []),
        "words": len(result.get("words") or []),
        "aligner_device": result.get("aligner_device"),
        "asr_device": result.get("asr_device"),
        "asr_elapsed": result.get("asr_elapsed"),
    }
    print(json.dumps(payload, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001 - 让父进程拿到真实原因
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), flush=True)
        raise
