"""Copy verified commercial exports to the archive independently of the web UI."""
from __future__ import annotations

import hashlib
import logging
import shutil
import threading
import time
from pathlib import Path

from . import config
from .store import now, read, write

LOG = logging.getLogger(__name__)


def _state_path(receipt: Path) -> Path:
    return config.WORK / "export-archive" / receipt.parent.name / receipt.name


def status(receipt: Path) -> dict:
    return read(_state_path(receipt), {"state": "pending"})


def _digest(path: Path) -> bytes:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def _copy(source: Path, destination: Path) -> None:
    if destination.is_file() and _digest(source) == _digest(destination):
        return
    if destination.exists():
        raise FileExistsError(f"归档目录已有不同内容的文件：{destination.name}")
    staging = destination.with_name(destination.name + ".copying")
    shutil.copyfile(source, staging)
    if _digest(source) != _digest(staging):
        raise OSError(f"归档校验失败：{source.name}")
    staging.rename(destination)


def archive_ready() -> None:
    root = config.LIBRARY / "exports"
    for receipt_path in sorted(root.glob("*/*.receipt.json"), reverse=True):
        receipt = read(receipt_path, {}) or {}
        if receipt.get("mode") != "final" or not receipt.get("verified_at"):
            continue
        state = status(receipt_path)
        if state.get("state") == "archived" and state.get("verified_at") == receipt["verified_at"]:
            continue
        try:
            target = config.EXPORT_ARCHIVE / receipt_path.parent.name
            target.mkdir(parents=True, exist_ok=True)
            archived = {}
            for key in ("mp4", "cover", "package"):
                if receipt.get(key):
                    source = receipt_path.parent / Path(receipt[key]).name
                    dest = target / source.name
                    _copy(source, dest)
                    archived[key] = str(dest)
            archived_receipt = target / receipt_path.name
            write(archived_receipt, {**receipt, **archived})
            write(_state_path(receipt_path), {"state": "archived", "at": now(),
                                             "verified_at": receipt["verified_at"], **archived})
        except OSError as exc:
            write(_state_path(receipt_path), {"state": "pending", "at": now(), "error": str(exc)})
            LOG.warning("成片归档待重试：%s", exc)
            if not isinstance(exc, FileExistsError):
                break


def start() -> None:
    def loop() -> None:
        while True:
            archive_ready()
            time.sleep(60)

    threading.Thread(target=loop, name="export-archive", daemon=True).start()
