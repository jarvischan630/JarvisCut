"""按情绪生成原创配乐床（本地合成，不依赖版权曲库），并做人声闪避混音。

情绪参数与现有商业版一致：暖调电钢琴 / 轻快拨弦 / 都市律动 / 午后木吉他 / 轻步节奏。
"""
from __future__ import annotations

import numpy as np

MOODS = {
    "暖调电钢琴": (86, 2, [0, 5, 2, 7], "keys"),
    "轻快拨弦": (96, 7, [0, 2, 5, 7], "pluck"),
    "都市律动": (91, 5, [0, 5, 7, 2], "keys"),
    "午后木吉他": (89, 0, [0, 7, 2, 5], "pluck"),
    "轻步节奏": (98, 9, [0, 5, 2, 7], "pluck"),
}
RATE = 24000
SR = 48000
CHUNK = 960  # 20 ms


def to_rate(data: np.ndarray, source: int = RATE, target: int = SR) -> np.ndarray:
    """配乐按 24 kHz 合成省 CPU，但成片音轨是 48 kHz；这里做线性重采样，别让它变成 2 倍速。"""
    if source == target or not len(data):
        return data.astype(np.float32)
    count = int(round(len(data) * target / source))
    x_old = np.linspace(0.0, 1.0, len(data), endpoint=False)
    x_new = np.linspace(0.0, 1.0, count, endpoint=False)
    return np.stack([np.interp(x_new, x_old, data[:, 0]),
                     np.interp(x_new, x_old, data[:, 1])], axis=1).astype(np.float32)


def bed(seconds: float, mood: str = "暖调电钢琴") -> np.ndarray:
    """返回 (n, 2) float32 立体声。同样参数永远得到同样结果（固定随机种子）。"""
    if mood not in MOODS:
        mood = "暖调电钢琴"
    bpm, key, chords, instrument = MOODS[mood]
    length = int(np.ceil(seconds * RATE))
    music = np.zeros((length, 2), dtype=np.float32)
    rng = np.random.default_rng(240 + key)
    beat = 60 / bpm

    def place(start: float, signal: np.ndarray, pan: float) -> None:
        a = max(0, round(start * RATE))
        n = min(len(signal), length - a)
        if n <= 0:
            return
        gains = np.sqrt([(1 - pan) * 0.5, (1 + pan) * 0.5])
        music[a:a + n] += (signal[:n, None] * gains).astype("float32")

    def note(start: float, midi: float, sec: float, level: float, pan: float, bass: bool = False) -> None:
        t = np.arange(max(1, round(sec * RATE)), dtype=np.float32) / RATE
        phase = 2 * np.pi * 440 * 2 ** ((midi - 69) / 12) * t
        decay = 0.55 if bass else (0.30 if instrument == "pluck" else 0.77)
        envelope = (1 - np.exp(-t / (0.011 if bass else 0.014))) * np.exp(-t / decay)
        envelope *= np.clip((sec - t) / (0.1 if bass else 0.16), 0, 1)
        if bass:
            tone = np.sin(phase) + 0.17 * np.sin(2 * phase)
        elif instrument == "pluck":
            tone = np.sin(phase) + 0.33 * np.exp(-4 * t) * np.sin(2 * phase) + 0.17 * np.exp(-7 * t) * np.sin(3 * phase)
        else:
            tone = np.sin(phase + 0.62 * np.exp(-3.6 * t) * np.sin(2 * phase)) + 0.12 * np.sin(2 * phase)
        place(start, level * envelope * tone, pan)

    for bar in range(int(np.ceil(seconds / (4 * beat))) + 1):
        degree = chords[bar % len(chords)]
        semitones = [0, 3, 7, 10] if degree == 2 else ([0, 4, 7, 10] if degree == 7 else [0, 4, 7, 11])
        start = bar * 4 * beat
        root = 48 + key + degree
        for offset, amp in ((0.0, 0.34), (1.5, 0.17), (2.75, 0.24)):
            for k, interval in enumerate(semitones):
                note(start + offset * beat + k * (0.024 if instrument == "pluck" else 0.011),
                     root + interval + (12 if k == 0 else 0), 1.35 * beat, amp * (0.88 + 0.12 * rng.random()),
                     (k - 1.5) * 0.22)
        for offset, octave, amp in ((0, 0, 0.46), (2, 0, 0.28), (3.45, 7, 0.17)):
            note(start + offset * beat, root - 12 + octave, 0.70 * beat, amp, 0.0, True)
        if bar % 4 in (1, 3):
            for k, offset in enumerate((1.5, 2.25, 3.5)):
                note(start + offset * beat, root + 12 + semitones[(k + bar) % 4], 0.51 * beat, 0.11, 0.27)
        for j in range(8):
            at = start + j * beat / 2 + (0.018 if j % 2 else 0)
            t = np.arange(round(0.048 * RATE), dtype=np.float32) / RATE
            noise = rng.standard_normal(len(t)).astype("float32")
            hat = np.diff(noise, prepend=noise[0]) * np.exp(-t / 0.010) * (0.027 if j % 2 else 0.034)
            place(at, hat, 0.30 if j % 2 else -0.18)
        for offset in (1, 3):
            t = np.arange(round(0.074 * RATE), dtype=np.float32) / RATE
            rim = (np.sin(2 * np.pi * 710 * t) * np.exp(-t / 0.012)
                   + 0.26 * rng.standard_normal(len(t)) * np.exp(-t / 0.008)) * 0.13
            place(start + offset * beat, rim, -0.13)
    axis = np.arange(length, dtype=np.float32) / RATE
    music *= (np.minimum(1, axis / 0.38) * np.clip((seconds - axis) / 1.05, 0, 1))[:, None]
    return music


def duck(speech: np.ndarray, music: np.ndarray) -> tuple[np.ndarray, dict]:
    """按 20 ms 能量把人声段落的配乐压到约 -20 dB，静音段放回来。"""
    samples = min(len(speech), len(music))
    speech, music = speech[:samples], music[:samples]
    padded = np.pad(speech, ((0, (-samples) % CHUNK), (0, 0)))
    rms = np.sqrt(np.mean(padded.reshape(-1, CHUNK, 2) ** 2, axis=(1, 2)))
    gate = max(0.014, float(np.quantile(rms, 0.75)) * 0.25)
    level = 1.0
    env = []
    for volume in rms:
        target = 0.64 if volume > gate else 1.0
        level += (target - level) * (0.45 if target < level else 0.053)
        env.append(level)
    music *= np.interp(np.arange(samples), np.arange(len(env)) * CHUNK, env).astype("float32")[:, None]
    active = np.repeat(rms > gate, CHUNK)[:samples]
    if active.any():
        voice_rms = float(np.sqrt(np.mean(speech[active] ** 2)))
        music_rms = float(np.sqrt(np.mean(music[active] ** 2)))
        if music_rms > 1e-6:
            music *= voice_rms * 10 ** (-20 / 20) / music_rms
    peak = float(np.max(np.abs(speech + music))) if samples else 0.0
    scale = min(1.0, 0.955 / peak) if peak > 0 else 1.0
    speech *= scale
    music *= scale
    measured = {
        "sample_peak_dbfs": round(20 * np.log10(max(1e-9, peak * scale)), 2),
        "voice_active_ratio": round(float(active.mean()) if samples else 0, 3),
    }
    return speech + music, measured
