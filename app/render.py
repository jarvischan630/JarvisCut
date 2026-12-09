"""最终成片渲染：逐镜变速、烧字幕、原创配乐、人声闪避、技术核验、可编辑工程。

一条命令产出两样东西：
1. 商用成片 MP4（1080×1920 / 30fps / H.264 / AAC 192k / 1.2 倍速）
2. 可交给 ADu Director 精修的 `.motion` 工程（同一条 1.2 倍时间线）
校验不过就不算完成。
"""
from __future__ import annotations

import json
from html import escape
import math
import re
import shutil
import subprocess
import tempfile
import wave
import zipfile
from pathlib import Path

import numpy as np

from . import config, fine_cut, library, music, official_style
from .store import now, read, safe_name, write


class RenderError(RuntimeError):
    pass


def run(args: list, timeout: int = 3600, pipe: bool = False, cwd: Path | None = None) -> bytes:
    result = subprocess.run([str(a) for a in args], timeout=timeout, cwd=cwd,
                            stdout=subprocess.PIPE if pipe else subprocess.DEVNULL,
                            stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RenderError(result.stderr.decode("utf-8", "replace")[-1500:])
    return result.stdout or b""


def ffprobe(path: Path) -> dict:
    if not config.FFPROBE:
        raise RenderError("缺少 ffprobe，无法做技术核验")
    out = run([config.FFPROBE, "-v", "error", "-show_entries",
               "format=duration:stream=codec_type,codec_name,width,height,nb_frames,duration,sample_rate,channels",
               "-of", "json", path], pipe=True)
    return json.loads(out.decode("utf-8", "replace") or "{}")


def has_audio(path: Path) -> bool:
    return any(s.get("codec_type") == "audio" for s in ffprobe(path).get("streams", []))


def _aligned_path(record: dict) -> Path | None:
    session_id, seg_id = record.get("session_id"), record.get("seg_id")
    candidates = []
    if session_id and seg_id:
        candidates.append(config.WORK / session_id / "asr" / seg_id / "aligned.json")
    source = Path(record.get("source") or "")
    if source.name:
        candidates.append(source.parent / "识别" / source.stem / "aligned.json")
    return next((p for p in candidates if p.is_file()), None)


def _words_by_sentence(aligned: dict | None, record: dict) -> list[list[dict]]:
    """按本片段的句子取字级时间码；没有对齐数据时退化为整句。"""
    rows = record.get("sentences") or []
    if not aligned:
        return [[{"text": row["text"], "start": row["start"], "end": row["end"]}] for row in rows]
    sentences = aligned.get("sentences") or []
    words = aligned.get("words") or []
    out = []
    for row in rows:
        index = row.get("n")
        if not isinstance(index, int) or index >= len(sentences):
            out.append([{"text": row["text"], "start": row["start"], "end": row["end"]}])
            continue
        first, last = sentences[index].get("word_start"), sentences[index].get("word_end")
        if not isinstance(first, int) or not isinstance(last, int) or last < first:
            out.append([{"text": row["text"], "start": row["start"], "end": row["end"]}])
            continue
        chunk = [{"text": (w.get("text") or w.get("display") or ""), "start": float(w["start"]),
                  "end": float(w["end"])} for w in words[first:last + 1]]
        chunk = [w for w in chunk if w["text"]]
        out.append(chunk or [{"text": row["text"], "start": row["start"], "end": row["end"]}])
    return out


MAX_CUE_CHARS = 13
BREAK_CHARS = "，。！？、；：…,.!?;:"


def _stream_starts(source: Path) -> tuple[float, float]:
    raw = run([config.FFPROBE, "-v", "error", "-skip_estimate_duration_from_pts", "1", "-show_entries",
               "format=start_time:stream=codec_type,start_time", "-of", "json", source], pipe=True)
    info = json.loads(raw)
    origin = float(info.get("format", {}).get("start_time", 0))
    starts = {stream["codec_type"]: float(stream.get("start_time", origin)) - origin
              for stream in reversed(info["streams"]) if stream["codec_type"] in {"audio", "video"}}
    if "audio" not in starts or "video" not in starts:
        raise RenderError(f"商业版需要视频和主播原声：{source.name}")
    return starts["audio"], starts["video"]


def _commercial_shot(record: dict, source: Path, original_frames: int, cache: dict) -> tuple[dict, int]:
    path = _aligned_path(record)
    if path is None:
        raise RenderError(f"缺少对齐，请重新转写：{source.name}")
    if path not in cache:
        aligned = read(path)
        if not aligned:
            raise RenderError(f"对齐数据不可读：{source.name}")
        cache[path] = aligned, _stream_starts(source)
    aligned, (origin, video_start) = cache[path]
    sentences = record["sentences"]
    sentence_timed = aligned.get("provider") == "jianying_srt"
    if sentence_timed:
        if record.get("edit_begin") or record.get("edit_end"):
            raise RenderError("剪映 SRT 只有句级时间码，不能使用逐字剪口")
        # SRT uses the media timeline, not the time origin of an extracted WAV.
        start, declared_end = max(0., origin, sentences[0]["start"]), sentences[-1]["end"]
        native_frames = math.floor((declared_end - start) * config.FPS + 1e-8)
        if native_frames < 1:
            raise RenderError(f"句级原声没有完整帧：{source.name}")
        # Round inward so a frame or audio padding cannot include an unselected next line.
        end = min(declared_end, start + native_frames / config.FPS)
        retained = [row for row in sentences if min(end, row["end"]) > max(start, row["start"])]
        lines = [(max(start, row["start"]), min(end, row["end"]), row["text"]) for row in retained]
    else:
        audio_path = path.with_name("audio.wav")
        if not audio_path.is_file():
            raise RenderError(f"缺少逐字对齐原声，请重新转写：{source.name}")
        try:
            first, last = fine_cut.word_slice(aligned, sentences[0]["n"], sentences[-1]["n"],
                                              record.get("edit_begin"), record.get("edit_end"))
            with wave.open(str(audio_path), "rb") as wav:
                start, end, native_frames, lines = fine_cut.resolve(
                    aligned, wav, (first, last), config.FPS, record.get("corrections", {}),
                    record.get("subtitle_script"), record.get("caption_lines"))
            retained = [row for row in sentences if
                        aligned["sentences"][row["n"]]["word_start"] <= last and
                        aligned["sentences"][row["n"]]["word_end"] >= first]
        except (ValueError, IndexError, KeyError, TypeError, wave.Error) as exc:
            raise RenderError(f"无法核实原声剪口：{record.get('id') or source.name} · {exc}") from exc
    first_frame = round(original_frames / config.SPEED)
    frames = round((original_frames + native_frames) / config.SPEED) - first_frame
    cursor = first_frame / config.FPS
    shot_end = cursor + frames / config.FPS
    cues = [{"start": round(cursor + (left - start) / config.SPEED, 3),
             "end": round(min(shot_end, cursor + (right - start) / config.SPEED), 3),
             "text": text} for left, right, text in lines if cursor + (left - start) / config.SPEED < shot_end]
    if not cues:
        raise RenderError(f"没有可核实的原声字幕：{record.get('id') or source.name}")
    in_s, out_s = (start, end) if sentence_timed else (round(start + origin, 4), round(end + origin, 4))
    shot = {"in_s": in_s, "out_s": out_s, "frames": frames, "cues": cues,
            "audio_start": origin, "video_start": video_start}
    if sentence_timed:
        shot["caption_timing"] = "sentence"
    keys = record.get("sentence_keys")
    if keys is not None:
        shot["sentence_keys"] = [keys[row["n"]] for row in retained]
    elif record.get("id"):
        shot["sentence_keys"] = [library.sentence_key(record, row) for row in retained]
    return shot, native_frames


def build_plan(takes: list[dict], commercial: bool = False) -> dict:
    """把"同一款的多条 take"排成一条 1.2 倍时间线，同时算好字幕。"""
    shots = []
    cursor = 0.0
    original_frames = 0
    cache = {}
    for record in takes:
        source = Path(record["source"])
        if not source.is_file():
            raise RenderError(f"源片不存在：{source}")
        shot = {"source": str(source), "offset": round(cursor, 3),
                "session_id": record.get("session_id"),
                "text": record.get("text") or "", "record_id": record.get("id"),
                "role": record.get("edit_role") or record.get("sku") or ""}
        if commercial:
            resolved, native_frames = _commercial_shot(record, source, original_frames, cache)
            shot.update(resolved)
            original_frames += native_frames
            shots.append(shot)
            cursor = round(original_frames / config.SPEED) / config.FPS
            continue
        local_in, local_out = float(record["local_in"]), float(record["local_out"])
        duration = max(0.3, local_out - local_in)
        frames = max(1, round(duration / config.SPEED * config.FPS))
        aligned = read(_aligned_path(record)) if _aligned_path(record) else None
        per_sentence = _words_by_sentence(aligned, record)
        cues = []
        for chunk in per_sentence:
            line: list[dict] = []
            for word in chunk:
                line.append(word)
                text = "".join(w["text"] for w in line)
                if len(text) >= MAX_CUE_CHARS or (text and text[-1] in BREAK_CHARS):
                    cues.append(self_cue(line, local_in, cursor))
                    line = []
            if line:
                cues.append(self_cue(line, local_in, cursor))
        shots.append({**shot,
            "in_s": round(local_in, 3),
            "out_s": round(local_out, 3),
            "frames": frames,
            "cues": cues,
        })
        cursor += frames / config.FPS
    frames_total = sum(shot["frames"] for shot in shots)
    return {
        "shots": shots,
        "frames": frames_total,
        "seconds": round(frames_total / config.FPS, 3),
        "speed": config.SPEED,
    }


def self_cue(line: list[dict], local_in: float, offset: float) -> dict:
    start = max(0.0, (line[0]["start"] - local_in) / config.SPEED) + offset
    end = max(start + 0.25, (line[-1]["end"] - local_in) / config.SPEED + offset)
    return {"start": round(start, 3), "end": round(end, 3), "text": "".join(w["text"] for w in line)}


def ass_time(value: float) -> str:
    value = max(0.0, value)
    total = round(value * 100)
    return f"{total // 360000}:{total // 6000 % 60:02}:{total // 100 % 60:02}.{total % 100:02}"


def build_ass(plan: dict, width: int, height: int, style: str = "classic", cover: str | None = None) -> str:
    official = style == "official"
    font = max(14, round(height * (.027 if official else .038)))
    margin_y = round(height * (official_style.CAPTION_Y if official else .610))
    outline = max(1.4, width * .0028) if official else 4
    head = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {width}\nPlayResY: {height}\nScaledBorderAndShadow: yes\nWrapStyle: 2\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic,"
        " Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL,"
        " MarginR, MarginV, Encoding\n"
        f"Style: Narration,Microsoft YaHei,{font},&H00FFFFFF,&H00FFFFFF,&H00100C0A,&H99181818,0,0,0,0,100,100,"
        f"1,0,1,{outline:.2f},0,5,{round(width * 0.037)},{round(width * 0.037)},0,1\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    rows = []
    gold = "&H" + "".join(reversed(re.findall("..", official_style.GOLD[1:]))) + "&"
    for shot in plan["shots"]:
        for cue in shot["cues"]:
            text = cue["text"].replace("\n", " ").replace("{", "(").replace("}", ")")
            if official:
                text = text.strip("，。！？；： ")
                segments = official_style.spans(text, shot["role"] == "hook")
                text = "".join((r"{\c" + gold + "}" + fragment + r"{\c}") if accent else fragment
                               for fragment, accent in segments)
            if text.strip():
                wrap = r"\q0" if shot.get("caption_timing") == "sentence" else ""
                rows.append(f"Dialogue: 0,{ass_time(cue['start'])},{ass_time(cue['end'])},Narration,,0,0,0,,"
                            f"{{\\pos({round(width / 2)},{margin_y}){wrap}}}{text}")
    if cover:
        title = cover.replace("{", "(").replace("}", ")")
        rows = [f"Dialogue: 0,0:00:00.00,0:00:01.00,Narration,,0,0,0,,"
                f"{{\\pos({width // 2},{round(height * .62)})\\fs{round(height * .042)}"
                f"\\bord{outline * 1.5:.2f}\\c{gold}}}{title}"]
    return head + "\n".join(rows) + "\n"


def _encode_shot(shot: dict, index: int, scratch: Path, width: int, height: int, crf: int) -> tuple[Path, Path]:
    video = scratch / f"v{index:02}.mp4"
    sound = scratch / f"a{index:02}.wav"
    duration = shot["out_s"] - shot["in_s"]
    vf = (f"fps={config.FPS},crop=trunc(min(iw\\,ih*9/16)/2)*2:ih,"
          f"scale={width}:{height}:flags=bicubic,setsar=1,"
          f"setpts=(PTS-STARTPTS)/{config.SPEED},fps={config.FPS},"
          f"tpad=stop_mode=clone:stop_duration=2")
    precise = "audio_start" in shot
    picture_in = max(shot["in_s"], shot["video_start"]) if precise else shot["in_s"]
    lead_frames = round((picture_in - shot["in_s"]) * config.FPS / config.SPEED)
    if lead_frames >= shot["frames"]:
        raise RenderError(f"所选原声没有同步画面：{shot['record_id']}")
    if lead_frames:
        vf += f",tpad=start_mode=clone:start={lead_frames}"
    run([config.FFMPEG, "-y", "-v", "error", "-threads", "2", "-ss", f"{picture_in:.6f}",
         "-t", f"{shot['out_s'] - picture_in:.6f}", "-i", shot["source"], "-an", "-vf", vf,
         "-frames:v", shot["frames"], "-c:v", "libx264", "-threads", "2", "-preset", "veryfast",
         "-crf", str(crf), "-pix_fmt", "yuv420p", "-video_track_timescale", "90000", video])
    if precise:
        pre = min(.35, max(0., shot["in_s"] - shot["audio_start"]))
        begin = max(0., shot["in_s"] - pre)
        source = shot["source"]
        seek = ["-i", source, "-ss", f"{begin:.6f}"] if begin <= shot["video_start"] else ["-ss", f"{begin:.6f}", "-i", source]
        pcm = run([config.FFMPEG, "-v", "error", *seek, "-map", "0:a:0", "-t", f"{pre + duration + .35:.6f}",
                   "-ar", str(config.SR), "-ac", "2", "-f", "s16le", "pipe:1"], pipe=True)
        samples = np.frombuffer(pcm, dtype="<i2").reshape(-1, 2)
        first = round(pre * config.SR)
        count = round(duration * config.FPS) * config.SR // config.FPS
        samples = samples[first:first + count].copy()
        if count - len(samples) > .22 * config.SR:
            raise RenderError(f"原声缺字风险：{shot['record_id']}")
        samples = np.pad(samples, ((0, count - len(samples)), (0, 0)))
        fade = min(round(.004 * config.SR), len(samples) // 2)
        if fade:
            ramp = np.linspace(0, 1, fade)[:, None]
            samples[:fade] = samples[:fade] * ramp
            samples[-fade:] = samples[-fade:] * ramp[::-1]
        with wave.open(str(sound), "wb") as wav:
            wav.setparams((2, 2, config.SR, 0, "NONE", "not compressed"))
            wav.writeframes(samples.tobytes())
    elif has_audio(Path(shot["source"])):
        run([config.FFMPEG, "-y", "-v", "error", "-ss", f"{shot['in_s']:.3f}", "-t", f"{duration:.3f}",
             "-i", shot["source"], "-vn", "-af", f"atempo={config.SPEED}", "-ar", str(config.SR), "-ac", "2",
             "-c:a", "pcm_s16le", sound])
    else:
        run([config.FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i",
             f"anullsrc=r={config.SR}:cl=stereo", "-t", f"{duration / config.SPEED:.3f}",
             "-c:a", "pcm_s16le", sound])
    probe = ffprobe(video)
    got = int(next((s.get("nb_frames") for s in probe.get("streams", []) if s.get("codec_type") == "video"), 0) or 0)
    if got != shot["frames"]:
        raise RenderError(f"第 {index} 镜帧数不符：期望 {shot['frames']}，实际 {got}")
    return video, sound


def _read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as handle:
        if handle.getsampwidth() != 2 or handle.getnchannels() != 2:
            raise RenderError(f"音轨格式异常：{path.name}")
        data = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2").reshape(-1, 2)
    return data.astype(np.float32) / 32768.0


def _write_wav(path: Path, data: np.ndarray) -> None:
    with wave.open(str(path), "wb") as handle:
        handle.setparams((2, 2, config.SR, 0, "NONE", "not compressed"))
        handle.writeframes(np.rint(np.clip(data, -1, 1) * 32767).astype("<i2").tobytes())


def _package(plan: dict, scratch: Path, videos: list[Path], sounds: list[Path], mixed: Path,
             title: str, mood: str, out: Path, style: str, cover: Path | None) -> Path:
    import uuid
    stamp = now()
    payload = {
        "format": "adudir-motion-project", "specVersion": "2.0.0",
        "packageProfile": "adudir-motion-project/2",
        "project": {"id": str(uuid.uuid4()), "name": title, "createdAt": stamp, "updatedAt": stamp,
                    "revision": 1, "origin": {"made": "scratch", "at": stamp}},
        "runtime": {"profile": "adudir.composition/1", "entry": "composition.html",
                    "engine": "adudir-motion-studio"},
    }
    shot_rows, assets = [], []
    for index, shot in enumerate(plan["shots"], 1):
        key = f"{index:02}"
        # Recover the exact frame clock before adding duration to the rounded display offset.
        start = round(shot["offset"] * config.FPS) / config.FPS
        length = shot["frames"] / config.FPS
        shot_rows.append({
            "key": key, "role": shot.get("role") or "镜头", "text": shot["text"],
            "start": round(start, 3), "end": round(start + length, 3),
            "src": f"assets/v{key}.mp4", "audio": f"assets/a{key}.wav",
            "cues": shot["cues"],
        })
        assets.append((videos[index - 1], f"assets/v{key}.mp4"))
        assets.append((sounds[index - 1], f"assets/a{key}.wav"))
    assets.append((mixed, "assets/bgm-mix.wav"))
    videos_html = "\n".join(
        f'<video id="v{row["key"]}" title="{escape(row["role"])}" src="{row["src"]}#t=0,{row["end"] - row["start"]:.8f}" '
        f'at="{row["start"]:.8f}" muted volume="0"></video>' for row in shot_rows)
    audio_html = "\n".join(
        f'<audio id="a{row["key"]}" title="{escape(row["role"])}" src="{row["audio"]}#t=0,{row["end"] - row["start"]:.8f}" '
        f'at="{row["start"]:.8f}"></audio>' for row in shot_rows)
    caption_html = []
    for row in shot_rows:
        for cue in row["cues"]:
            official = style == "official"
            fragments = official_style.spans(cue["text"].strip("，。！？；： "), row["role"] == "hook") if official else [(cue["text"], False)]
            content = "".join(f'<span style="color:{official_style.GOLD}">{escape(part)}</span>' if accent
                              else escape(part) for part, accent in fragments)
            y, size = (69, 52) if official else (61, 73)
            caption_html.append(
                f'<div at="{cue["start"]:.3f}" duration="{max(.02, cue["end"] - cue["start"]):.3f}" '
                f'style="position:absolute;left:4%;right:4%;top:{y}%;transform:translateY(-50%);'
                f'text-align:center;font:{size}px Microsoft YaHei;color:white;'
                f'paint-order:stroke fill;-webkit-text-stroke:3px #100c0a">{content}</div>')
    effects_html = ""
    if cover:
        assets.extend([(cover, "assets/cover.jpg"), (scratch / "style.json", "assets/style.json"),
                       (scratch / "cover-frame.jpg", "assets/cover-frame.jpg")])
        for role in official_style.FX_FREQUENCIES:
            if (scratch / f"fx-{role}.wav").is_file():
                assets.append((scratch / f"fx-{role}.wav", f"assets/fx-{role}.wav"))
        effects_html = "\n".join(
            f'<audio title="{fx["role"]}" src="assets/fx-{fx["role"]}.wav" at="{fx["at"]:.3f}"></audio>'
            for fx in official_style.effects(plan))
    html = ('<!doctype html>\n<html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=1080, height=1920"><meta name="film-fps" content="30">'
            '</head><body>\n<section title="直播实拍">\n' + videos_html +
            '\n</section>\n<section title="主播原声">\n' + audio_html +
            '\n</section>\n<section title="字幕">\n' + "\n".join(caption_html) +
            '\n</section>\n<section title="背景音乐"><audio src="assets/bgm-mix.wav" at="0">'
            '</audio></section>\n<section title="短提示音">\n' + effects_html + '\n</section></body></html>')
    markers = [{"id": "k" + row["key"], "t": row["start"], "color": "blue", "name": row["role"]} for row in shot_rows]
    out.parent.mkdir(parents=True, exist_ok=True)
    partial = out.with_suffix(".motion.partial")
    with zipfile.ZipFile(partial, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("motion.json", json.dumps(payload, ensure_ascii=False))
        archive.writestr("composition.html", html)
        if cover:
            preset = json.loads((scratch / "style.json").read_text(encoding="utf-8"))
            cover_label = escape(preset["cover"]["text"])
            archive.writestr("cover.html", '<!doctype html><meta charset="utf-8"><title>封面</title>'
                             '<main style="position:relative;width:min(100vw,56.25vh);aspect-ratio:9/16;'
                             'container-type:inline-size;margin:auto"><img src="assets/cover-frame.jpg" '
                             'style="width:100%;display:block" alt="">'
                             f'<div contenteditable="true" style="position:absolute;inset:62% 6% auto;'
                             f'transform:translateY(-50%);text-align:center;color:{official_style.GOLD};'
                             'font:7.4cqw Microsoft YaHei;paint-order:stroke fill;-webkit-text-stroke:.5cqw #100c0a">'
                             f'{cover_label}</div></main>')
        archive.writestr(".adudir-motion/markers.json", json.dumps(markers, ensure_ascii=False))
        archive.writestr(".adudir-motion/settings.json", '{"filmMotion":"standard"}')
        archive.writestr(".adudir-motion/shots.json", json.dumps(shot_rows, ensure_ascii=False))
        archive.writestr(".adudir-motion/music.json", json.dumps({"mood": mood}, ensure_ascii=False))
        archive.write(scratch / "captions.ass", "assets/captions.ass")
        for path, name in assets:
            archive.write(path, name)
    with zipfile.ZipFile(partial) as archive:
        if archive.testzip():
            raise RenderError("工程包校验失败")
    partial.replace(out)
    return out


def export(takes: list[dict], title: str, out_dir: Path, mode: str = "final", mood: str = "暖调电钢琴",
           make_package: bool = True, report=None, style: str = "classic", review_id: str | None = None,
           short: bool = False) -> dict:
    """report(stage, percent, detail)：给界面用的分阶段进度，失败也不影响渲染。"""

    def tell(stage: str, percent: int, detail: str = "") -> None:
        if report is None:
            return
        try:
            report(stage, max(0, min(100, int(percent))), detail)
        except Exception:  # noqa: BLE001 - 进度上报绝不能打断渲染
            pass

    if not takes:
        raise RenderError("没有可导出的选入片段")
    if not (config.FFMPEG.is_file() and config.FFPROBE):
        raise RenderError("缺少 FFmpeg / ffprobe")
    config.WORK.mkdir(parents=True, exist_ok=True)
    width, height = (540, 960) if mode == "draft" else (1080, 1920)
    crf = 26 if mode == "draft" else 18
    tell("planning", 1, "核对字幕时间码与原声剪口" if review_id else "生成草稿时间线")
    plan = build_plan(takes, commercial=review_id is not None)
    low, high = (30, 42) if short else (60, 80)
    if review_id and (short or style == "classic") and not low * config.FPS <= plan["frames"] <= high * config.FPS:
        raise RenderError(f"精剪后 {plan['seconds']:.1f} 秒，本次需要 {low}–{high} 秒，请重新定剪")
    out_dir.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="jarvis-render-", dir=str(config.WORK)))
    try:
        tell("planning", 3, f"{len(plan['shots'])} 个镜头 / {plan['seconds']:.1f} 秒")
        videos, sounds = [], []
        total = max(1, len(plan["shots"]))
        for index, shot in enumerate(plan["shots"], 1):
            tell("encoding", 5 + int(60 * (index - 1) / total), f"逐段编码 {index}/{total}")
            video, sound = _encode_shot(shot, index, scratch, width, height, crf)
            videos.append(video)
            sounds.append(sound)
        tell("encoding", 66, "逐段编码完成")
        list_file = scratch / "list.txt"
        list_file.write_text("ffconcat version 1.0\n" + "".join(
            f"file '{path.name}'\nduration {shot['frames'] / config.FPS:.9f}\n"
            for path, shot in zip(videos, plan["shots"])), encoding="ascii")
        tell("mixing", 70, "拼接画面")
        master = scratch / "master_v.mp4"
        run([config.FFMPEG, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", list_file,
             "-c", "copy", "-movflags", "+faststart", master])
        tell("mixing", 74, "拼接原声")
        speech_chunks = []
        seconds = plan["seconds"]
        target = int(round(seconds * config.SR))
        if review_id:
            original = scratch / "original.wav"
            with wave.open(str(original), "wb") as wav:
                wav.setparams((2, 2, config.SR, 0, "NONE", "not compressed"))
                for path in sounds:
                    with wave.open(str(path), "rb") as source:
                        wav.writeframes(source.readframes(source.getnframes()))
            pcm = run([config.FFMPEG, "-nostdin", "-v", "error", "-i", original,
                       "-af", f"atempo={config.SPEED},apad", "-t", f"{seconds:.8f}",
                       "-f", "s16le", "pipe:1"], pipe=True)
            voice = np.frombuffer(pcm, dtype="<i2").reshape(-1, 2).astype(np.float32) / 32768.0
            if len(voice) != target:
                raise RenderError(f"变速音轨样本数不符：{len(voice)} / {target}")
        for shot, path in zip(plan["shots"], sounds):
            target_samples = shot["frames"] * config.SR // config.FPS
            if review_id:
                start = round(shot["offset"] * config.FPS) * config.SR // config.FPS
                speech_chunks.append(voice[start:start + target_samples])
                continue
            chunk = _read_wav(path)
            if len(chunk) < target_samples:
                chunk = np.pad(chunk, ((0, target_samples - len(chunk)), (0, 0)))
            speech_chunks.append(chunk[:target_samples])
        if review_id:
            for shot, chunk in zip(plan["shots"], speech_chunks):
                threshold = .008  # PCM 振幅约 -42 dBFS
                count = config.SR // 10
                tail = (-len(chunk)) % count
                blocks = np.pad(chunk, ((0, tail), (0, 0))).reshape(-1, count, 2)
                voiced = np.sqrt(np.mean(blocks ** 2, axis=(1, 2))) >= threshold
                speech_points = np.flatnonzero(voiced)
                gaps = np.diff(np.r_[-1, speech_points, len(voiced)]) - 1
                if len(speech_points) == 0 or max(gaps) >= 18:
                    raise RenderError(f"{shot['record_id']} 原声存在整段或至少 1.8 秒低音量，请复听")
            speech = voice
        else:
            speech = np.concatenate(speech_chunks)
            if len(speech) < target:
                speech = np.pad(speech, ((0, target - len(speech)), (0, 0)))
            speech = speech[:target]
        measured = {}
        if mode == "final":
            bed = music.to_rate(music.bed(seconds, mood), music.RATE, config.SR)
            if len(bed) < target:
                bed = np.pad(bed, ((0, target - len(bed)), (0, 0)))
            tell("mixing", 78, "配乐与闪避")
            mixed, measured = music.duck(speech, bed[:target])
            _write_wav(scratch / "bgm.wav", bed[:target])
            if style == "official":
                for fx in official_style.effects(plan):
                    tone = official_style.sound(fx["role"])
                    at = round(fx["at"] * config.SR)
                    end = min(target, at + len(tone))
                    mixed[at:end] += tone[:end - at]
                    _write_wav(scratch / f"fx-{fx['role']}.wav", tone)
        else:
            mixed = speech
        _write_wav(scratch / "mixed.wav", mixed)
        tell("captioning", 82, "生成字幕")
        ass = scratch / "captions.ass"
        ass.write_text(build_ass(plan, width, height, style=style), encoding="utf-8-sig")
        cover = None
        if style == "official":
            cover_title = official_style.cover_text(takes)
            official_style.write_preset(scratch / "style.json", cover_title)
            cover_ass = scratch / "cover.ass"
            cover_ass.write_text(build_ass(plan, width, height, style=style, cover=cover_title), encoding="utf-8-sig")
            cover = out_dir / f"{safe_name(title)}.jpg"
            run([config.FFMPEG, "-y", "-v", "error", "-ss", "0.25", "-i", master,
                 "-vf", "ass=cover.ass", "-frames:v", "1", "-q:v", "2", cover], cwd=scratch)
            if make_package:
                run([config.FFMPEG, "-y", "-v", "error", "-ss", "0.25", "-i", master,
                     "-frames:v", "1", "-q:v", "2", scratch / "cover-frame.jpg"])
        tell("encoding", 86, "合成最终画面（烧字幕）")
        output = out_dir / f"{safe_name(title)}.mp4"
        # ASS 滤镜按 ffmpeg filter 语法解析，Windows 绝对路径里的冒号要转义；用相对路径 + cwd 最稳。
        run([config.FFMPEG, "-y", "-v", "error", "-threads", "3", "-i", master, "-i", scratch / "mixed.wav",
             "-map", "0:v:0", "-map", "1:a:0", "-vf", "ass=captions.ass", "-t", f"{seconds:.6f}",
             "-c:v", "libx264", "-threads", "3", "-preset", "veryfast", "-crf", str(crf),
             "-pix_fmt", "yuv420p", "-r", str(config.FPS), "-c:a", "aac", "-b:a", "192k",
             "-movflags", "+faststart", output], cwd=scratch)
        tell("verifying", 93, "四项校验")
        probe = ffprobe(output)
        video = next((s for s in probe.get("streams", []) if s.get("codec_type") == "video"), {})
        audio = next((s for s in probe.get("streams", []) if s.get("codec_type") == "audio"), {})
        frames = int(video.get("nb_frames") or 0)
        checks = {
            "width": int(video.get("width") or 0),
            "height": int(video.get("height") or 0),
            "frames": frames,
            "expected_frames": plan["frames"],
            "video_duration": float(video.get("duration") or 0),
            "audio_duration": float(audio.get("duration") or 0),
        }
        problems = []
        if (checks["width"], checks["height"]) != (width, height):
            problems.append(f"分辨率 {checks['width']}x{checks['height']}")
        if abs(frames - plan["frames"]) > 1:
            problems.append(f"帧数 {frames} != {plan['frames']}")
        if abs(checks["audio_duration"] - checks["video_duration"]) > 0.08:
            problems.append(f"音画时长差 {abs(checks['audio_duration'] - checks['video_duration']):.3f}s")
        if not audio:
            problems.append("没有音轨")
        if problems:
            raise RenderError("成片校验未通过：" + "；".join(problems))
        run([config.FFMPEG, "-v", "error", "-xerror", "-i", output, "-map", "0:v", "-map", "0:a",
             "-f", "null", "NUL"], timeout=1800)
        tell("verifying", 96, "整片解码校验")
        package = None
        if make_package and mode == "final":
            # 保存与 MP4 相同的主播分轨，包含整轨变速与混音限峰。
            for path, chunk in zip(sounds, speech_chunks):
                _write_wav(path, chunk)
            package = _package(plan, scratch, videos, sounds, scratch / "bgm.wav",
                               safe_name(title), mood, output.with_suffix(".motion"), style, cover)
        receipt = {
            "title": title,
            "mode": mode,
            "style": style,
            "review_id": review_id,
            "cover": str(cover) if cover else None,
            "sku": takes[0].get("sku"),
            "seconds": round(seconds, 3),
            "frames": plan["frames"],
            "resolution": f"{width}x{height}",
            "speed": config.SPEED,
            "music": mood if mode == "final" else None,
            "shots": [{"source": shot["source"], "in_s": shot["in_s"], "out_s": shot["out_s"],
                       "session_id": shot["session_id"],
                       "frames": shot["frames"], "text": shot["text"][:80],
                       **{key: shot[key] for key in ("sentence_keys", "caption_timing") if key in shot}}
                      for shot in plan["shots"]],
            "mp4": str(output),
            "package": str(package) if package else None,
            "bytes": output.stat().st_size,
            "checks": checks,
            "measured": measured,
            "verified_at": now(),
        }
        write(output.with_suffix(".receipt.json"), receipt)
        return receipt
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
