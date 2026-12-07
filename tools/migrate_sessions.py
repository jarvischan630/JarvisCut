"""把 data/sessions 里各场次的 recording_root 改到当前项目 data 目录（E 盘迁移用）。

用法：python tools/migrate_sessions.py
只改 session.json 里的 recording_root，不动任何媒体文件。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import config  # noqa: E402


def main() -> int:
    changed = 0
    for meta_path in sorted(config.RECORDING_ROOT.glob("*/session.json")):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print("跳过", meta_path, exc)
            continue
        target = str(meta_path.parent / "media")
        if meta.get("recording_root") != target:
            print(f"{meta_path.parent.name}: {meta.get('recording_root')} -> {target}")
            meta["recording_root"] = target
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
            changed += 1
    print(f"已更新 {changed} 个场次")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
