"""秦磊官方样片的可复用字幕、封面和短提示音配置。"""
from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np

from . import config

FONT = "Microsoft YaHei"
GOLD = "#efcd52"
WHITE = "#ffffff"
CAPTION_Y = 0.69
KEYWORDS = re.compile(r"羊毛绒|一体绒|羊毛|上身|后中|拉链|松紧|弯刀|版型|显瘦|不挑|保暖|百搭|轻盈|面料|垂感|收腰|领口")
FX_FREQUENCIES = {"hook": (520, 680), "proof": (850, 1210), "close": (580, 780)}

DETAILS = re.compile(r"三指加宽|松紧弹力腰|直筒偏微弯刀|直筒版型|加厚的呢子面料|羊毛|拉链|收腰|领口")

def detail(shot: dict) -> str:
    match = DETAILS.search(shot["text"]) if shot["role"] in {"proof", "detail", "fit"} else None
    return match.group() if match else ""


def spans(text: str, strong: bool) -> list[tuple[str, bool]]:
    if strong:
        return [(text, True)]
    out = []
    end = 0
    for match in KEYWORDS.finditer(text):
        out.extend([(text[end:match.start()], False), (match[0], True)])
        end = match.end()
    return [pair for pair in [*out, (text[end:], False)] if pair[0]]


def effects(plan: dict) -> list[dict]:
    return [{"at": shot["offset"], "role": shot["role"]} for shot in plan["shots"]
            if shot["role"] in FX_FREQUENCIES and
            (shot["role"] != "proof" or shot is next(s for s in plan["shots"] if s["role"] == "proof"))]


def sound(role: str) -> np.ndarray:
    time = np.arange(round(config.SR * .19), dtype=np.float32) / config.SR
    f0, f1 = FX_FREQUENCIES[role]
    attack = np.minimum(1, time / .012)
    tail = np.maximum(0, 1 - time / .19) ** 2.5
    signal = (.015 * np.sin(2 * np.pi * f0 * time) +
              .009 * np.sin(2 * np.pi * f1 * time)) * attack * tail
    return np.column_stack((signal, signal))


def cover_text(takes: list[dict]) -> str:
    value = next((take.get("style_name") for take in takes if take.get("style_name")), takes[0]["sku"])
    match = re.search(r"[「『“](.+?)[」』”]", value)
    title = match[1] if match else value.removeprefix("MBNL-F/").split(takes[0]["sku"])[0].strip(" -")
    # 常见商品卡保留最有辨识度的款名，避免把平台全名带进封面。
    return (title[-16:] or takes[0]["sku"])[:16]


def write_preset(path: Path, title: str) -> None:
    path.write_text(json.dumps({
        "title": title, "caption": {"font": FONT, "white": WHITE, "accent": GOLD,
                                    "top_ratio": CAPTION_Y, "max_run": 14, "outline_px_at_1080": 3},
        "cover": {"text": title, "top_ratio": .62, "alignment": "center"},
        "effects": {"hook": "短促双音", "proof": "清脆点按", "close": "收束双音",
                    "source": "Jarvis 合成音"},
    }, ensure_ascii=False, indent=2), encoding="utf-8")
