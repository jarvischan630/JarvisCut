"""路径、外部工具与可调参数。全部可用环境变量覆盖，便于换机与测试。"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"
DATA = ROOT / "data"


def _env_path(name: str, default: str | Path) -> Path:
    return Path(os.environ.get(name) or default)


# 长期资产：款库、未采用库、导出、场次归档
LIBRARY = _env_path("JARVIS_LIBRARY", r"D:\JarvisLibrary")
# 场次控制文件留在项目盘，录制媒体使用单独的路径。
SESSION_ROOT = DATA / "sessions"
RECORDING_ROOT = _env_path("JARVIS_RECORDINGS", SESSION_ROOT)
EXPORT_ARCHIVE = _env_path("JARVIS_EXPORT_ARCHIVE", r"E:\Project\Jarvis剪辑\JarvisWorkbench\成片")
# 中间产物（转写缓存、渲染临时）
WORK = _env_path("JARVIS_WORK", DATA / "work")

# 外部工具（复用已验证的本机环境，不重写）
YOUTUBE_PARTNER = _env_path("JARVIS_RECORDER_ROOT", r"D:\Project\Youtube-Partner")
RECORDER_PYTHON = YOUTUBE_PARTNER / ".venv" / "Scripts" / "python.exe"
ASR_HOME = _env_path("JARVIS_ASR_HOME", r"D:\Project\听写工坊")
ASR_PYTHON = ASR_HOME / "runtime" / "Scripts" / "python.exe"
FFMPEG = _env_path("JARVIS_FFMPEG", str(YOUTUBE_PARTNER / "runtime" / "bin" / "ffmpeg.exe"))
_FFPROBE_CANDIDATES = [
    Path(os.environ.get("JARVIS_FFPROBE") or ""),
    YOUTUBE_PARTNER / "runtime" / "bin" / "ffprobe.exe",
    Path(r"D:\Project\Live-Commerce-Clips\runtime\openfilm-ffmpeg\ffmpeg-9.0.2-essentials_build\bin\ffprobe.exe"),
]
FFPROBE = next((p for p in _FFPROBE_CANDIDATES if p and p.is_file()), None)
POWERSHELL = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
CARD_READER = ROOT / "tools" / "watch_edge_cards.ps1"

# 流水线参数
WINDOW_SECONDS = int(os.environ.get("JARVIS_WINDOW_SECONDS", "600"))     # 10 分钟一个分析窗
CONTEXT_SECONDS = int(os.environ.get("JARVIS_CONTEXT_SECONDS", "120"))   # 送模型时的前文
SEGMENT_SECONDS = int(os.environ.get("JARVIS_SEGMENT_SECONDS", "1800"))  # 录制封段
SPEED = float(os.environ.get("JARVIS_SPEED", "1.2"))
FPS = 30
SR = 48000
BOARD_MIN, BOARD_MAX = 3.0, 4.0          # 钩子前 3–5 秒（判定用，不硬卡）
TARGET_MIN, TARGET_MAX = 60.0, 80.0      # 成片目标（1.2 倍速后）
EXPORT_MIN, EXPORT_MAX = 30.0, 95.0      # 允许导出的宽区间（区间外只警告）
BLOCK_MIN_SECONDS = 12.0                  # 话题块最小
BLOCK_MAX_SECONDS = 90.0                  # 话题块最大
SILENCE_GAP = 1.2                         # 句间静音断块阈值

# 模型（b.ai DeepSeek；未配置时自动降级为规则归款）
MODEL = os.environ.get("JARVIS_MODEL", "deepseek-v4.1-flash")
MODEL_SCOPE = os.environ.get("JARVIS_MODEL_SCOPE", "https://api.b.ai/v1/chat/completions")
MODEL_MAX_TOKENS = int(os.environ.get("JARVIS_MODEL_MAX_TOKENS", "8192"))
MODEL_TIMEOUT = int(os.environ.get("JARVIS_MODEL_TIMEOUT", "180"))


def model_key() -> str | None:
    """优先级：环境变量 → OpenCode 凭据库（与本机既有用法一致）。JARVIS_MODEL=off 时强制走规则模式。"""
    if (os.environ.get("JARVIS_MODEL") or "").strip().lower() in ("off", "none", "rule", "rules"):
        return None
    key = os.environ.get("BAI_API_KEY") or os.environ.get("JARVIS_API_KEY")
    if key:
        return key.strip()
    db = Path.home() / ".local/share/opencode/opencode.db"
    try:
        with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
            row = conn.execute(
                "SELECT value FROM credential WHERE integration_id=? AND active=1", ("bai-deepseek",)
            ).fetchone()
    except (sqlite3.Error, OSError, ValueError):
        return None
    if not row:
        return None
    try:
        return json.loads(row[0]).get("key")
    except (ValueError, TypeError):
        return None


def ensure_dirs() -> None:
    for path in (LIBRARY, LIBRARY / "styles", LIBRARY / "idle", LIBRARY / "sessions", LIBRARY / "exports",
                 SESSION_ROOT, WORK):
        path.mkdir(parents=True, exist_ok=True)


def doctor() -> dict:
    property_reader = ROOT / "tools" / "read_ready.py"
    checks = {
        "python": {"ok": True, "detail": os.sys.version.split()[0]},
        "ffmpeg": {"ok": FFMPEG.is_file(), "detail": str(FFMPEG)},
        "ffprobe": {"ok": bool(FFPROBE and FFPROBE.is_file()), "detail": str(FFPROBE or "未找到")},
        "recorder_python": {"ok": RECORDER_PYTHON.is_file(), "detail": str(RECORDER_PYTHON)},
        "recorder_project": {"ok": (YOUTUBE_PARTNER / "liveclip" / "monitor.py").is_file(),
                             "detail": str(YOUTUBE_PARTNER)},
        "asr_python": {"ok": ASR_PYTHON.is_file(), "detail": str(ASR_PYTHON)},
        "asr_home": {"ok": (ASR_HOME / "backend.py").is_file() or (ASR_HOME / "backend").is_dir(),
                     "detail": str(ASR_HOME)},
        "card_reader": {"ok": CARD_READER.is_file(), "detail": str(CARD_READER)},
        "powershell": {"ok": POWERSHELL.is_file(), "detail": str(POWERSHELL)},
        "library": {"ok": True, "detail": str(LIBRARY)},
        "recordings": {"ok": True, "detail": str(RECORDING_ROOT)},
        "export_archive": {"ok": True, "detail": str(EXPORT_ARCHIVE) + "（成片校验后后台归档）"},
        "model_key": {"ok": bool(model_key()), "detail": "已配置 b.ai 凭据" if model_key() else
                      "未配置：归款会走规则模式（可用，但精度低）"},
    }
    checks["ready_for_record"] = {"ok": all(checks[k]["ok"] for k in
                                   ("ffmpeg", "recorder_python", "recorder_project", "card_reader", "powershell")),
                                   "detail": "录制+卡片所需组件"}
    checks["ready_for_export"] = {"ok": all(checks[k]["ok"] for k in ("ffmpeg", "ffprobe")),
                                  "detail": "渲染+校验所需组件"}
    checks["ready_for_asr"] = {"ok": all(checks[k]["ok"] for k in ("asr_python", "asr_home")),
                               "detail": "逐句转写所需组件"}
    return checks
