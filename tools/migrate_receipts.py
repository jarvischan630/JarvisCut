"""迁移收据里的绝对路径：E:\\JarvisLib → 项目 data 目录。

用法：python tools/migrate_receipts.py
只改 ready.json / ingest 收据里的 source/raw/receipt 字段，不动媒体文件。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import config  # noqa: E402

OLD_ROOTS = [r"E:\JarvisLib\sessions", r"E:/JarvisLib/sessions"]


def rewrite(value: str) -> str:
    for old in OLD_ROOTS:
        if value.lower().startswith(old.lower()):
            tail = value[len(old):].lstrip("\\/")
            return str(config.RECORDING_ROOT / tail.replace("/", "\\"))
    return value


def main() -> int:
    changed = 0
    for receipt in list(config.RECORDING_ROOT.glob("**/*.ready.json")) + list(config.RECORDING_ROOT.glob("*/runtime/ingest/*.json")):
        try:
            data = json.loads(receipt.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        before = json.dumps(data, ensure_ascii=False)
        for key in ("source", "raw", "receipt"):
            if isinstance(data.get(key), str):
                data[key] = rewrite(data[key])
        after = json.dumps(data, ensure_ascii=False)
        if after != before:
            receipt.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            changed += 1
    print(f"已改 {changed} 份收据")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
