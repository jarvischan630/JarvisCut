#!/usr/bin/env python3
"""开发主线状态层：登记、生成、校验。

会话会被归档、清空或换工具，**共享状态必须留在仓库里**。
没有登记的主线等于不存在。CI 跑 `check`，失败即红。

用法：
    python tools/state.py check
    python tools/state.py new CORE --owner "重放/归款/渲染"
    python tools/state.py touch CORE
"""
from __future__ import annotations

import datetime as dt
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE_DIR = ROOT / "docs" / "state"
INDEX = STATE_DIR / "INDEX.md"
FIELDS = ["归属", "分支", "head", "更新于", "做到哪", "下一步", "阻塞", "受影响"]
PLACEHOLDER = "待补"
FIELD_RE = re.compile(r"^-\s*([^：:]+)[：:]\s*(.*)$")
ID_RE = re.compile(r"^[A-Z][A-Z0-9-]*$", re.IGNORECASE)

TEMPLATE = """# {id} · {owner}

- 归属：{owner}
- 分支：{todo}
- head：{todo}
- 更新于：{today}
- 做到哪：{todo}
- 下一步：{todo}
- 阻塞：{todo}
- 受影响：{todo}
"""


def _git(*args: str) -> str | None:
    try:
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def read(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    body = {}
    for line in text.splitlines():
        match = FIELD_RE.match(line.strip())
        if match:
            body[match.group(1).strip()] = match.group(2).strip()
    return body


def index_rows() -> list[dict]:
    try:
        text = INDEX.read_text(encoding="utf-8")
    except OSError:
        return []
    rows = []
    for line in text.splitlines():
        if not line.startswith("|") or line.startswith("|---") or "| id |" in line:
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) >= 3 and ID_RE.match(cells[0]):
            rows.append({"id": cells[0], "file": cells[1], "owner": cells[2]})
    return rows


def check() -> int:
    problems = []
    rows = index_rows()
    if not rows:
        problems.append("docs/state/INDEX.md 里没有任何主线登记")
    for row in rows:
        path = STATE_DIR / row["file"]
        if not path.is_file():
            problems.append(f"{row['id']}：状态文件不存在 {row['file']}")
            continue
        body = read(path)
        for field in FIELDS:
            if field not in body:
                problems.append(f"{row['id']}：缺字段「{field}」")
            elif body[field] in ("", PLACEHOLDER):
                problems.append(f"{row['id']}：「{field}」仍是{PLACEHOLDER}")
    if problems:
        print("状态层校验失败：")
        for problem in problems:
            print("  -", problem)
        return 1
    print(f"状态层校验通过：{len(rows)} 条主线")
    return 0


def new(mainline_id: str, owner: str) -> int:
    if not ID_RE.match(mainline_id):
        print("主线编号只能用字母数字和连字符，且以字母开头")
        return 2
    path = STATE_DIR / f"{mainline_id}.md"
    if path.exists():
        print(f"{path} 已存在")
        return 1
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(TEMPLATE.format(id=mainline_id, owner=owner, todo=PLACEHOLDER, today=dt.date.today()),
                    encoding="utf-8")
    rows = index_rows()
    if not any(row["id"] == mainline_id for row in rows):
        text = INDEX.read_text(encoding="utf-8") if INDEX.exists() else (
            "# 开发主线状态索引\n\n唯一登记表。**没有登记的主线等于不存在。**\n\n| id | 状态文件 | 拥有模块 |\n|---|---|---|\n")
        text = text.rstrip() + f"\n| {mainline_id} | {mainline_id}.md | {owner} |\n"
        INDEX.write_text(text, encoding="utf-8")
    print(f"已登记 {mainline_id} -> {path}")
    return 0


def touch(mainline_id: str) -> int:
    path = STATE_DIR / f"{mainline_id}.md"
    if not path.is_file():
        print(f"{path} 不存在，先 new")
        return 1
    text = path.read_text(encoding="utf-8")
    head = (_git("rev-parse", "--short", "HEAD") or "(未提交)")
    today = dt.date.today().isoformat()
    text = re.sub(r"^- 更新于：.*$", f"- 更新于：{today}", text, flags=re.M)
    text = re.sub(r"^- head：.*$", f"- head：{head}", text, flags=re.M)
    path.write_text(text, encoding="utf-8")
    print(f"已更新 {mainline_id}：{today} / {head}")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    command = argv[1]
    if command == "check":
        return check()
    if command == "new" and len(argv) >= 3:
        owner = argv[argv.index("--owner") + 1] if "--owner" in argv else "未指定"
        return new(argv[2], owner)
    if command == "touch" and len(argv) >= 3:
        return touch(argv[2])
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
