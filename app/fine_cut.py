"""Word anchors and quiet cut points from the 1206 commercial workflow."""
from __future__ import annotations

import math
import wave

import numpy as np

from .subtitles import make_captions


def quiet(wav: wave.Wave_read, a: float, b: float, preferred: float) -> float:
    if a >= b or b - a < .006:
        return max(0., min(b, preferred))
    sr = wav.getframerate()
    channels = wav.getnchannels()
    radius = round(.004 * sr)
    base = min(wav.getnframes(), max(0, round(a * sr) - radius))
    wav.setpos(base)
    samples = wav.readframes(max(0, round(b * sr) + radius - base))
    pcm = np.frombuffer(samples, dtype='<i2').reshape(-1, channels).mean(axis=1)

    def level(at):
        center = round(at * sr) - base
        pulse = pcm[max(0, center - radius):max(1, center + radius)]
        return float(np.sqrt(np.mean(pulse * pulse))) + 400 * abs(at - preferred) if len(pulse) else 100000

    return float(min(np.arange(a, b, .0025), key=level))


def word_slice(aligned: dict, first_sentence: int, last_sentence: int,
               begin: str | None = None, end: str | None = None) -> tuple[int, int]:
    sentences = aligned['sentences']
    words = aligned['words']
    base = sentences[first_sentence]['word_start']
    first, last = base, sentences[last_sentence]['word_end']
    candidates = words[first:last + 1]
    phrase = ''.join(word['text'] for word in candidates)
    offsets = [0]
    for word in candidates:
        offsets.append(offsets[-1] + len(word['text']))
    if begin:
        first = base + offsets.index(phrase.index(begin))
    if end:
        last = base + offsets.index(phrase.index(end, offsets[first - base]) + len(end)) - 1
    if last < first:
        raise ValueError('原声切点顺序异常')
    return first, last


def resolve(aligned: dict, wav: wave.Wave_read, word_range: tuple[int, int], fps: int,
            fixes: dict, script: str | None = None, caption_lines: list | None = None) -> tuple:
    first, last = word_range
    all_words = aligned['words']
    words = all_words[first:last + 1]
    w0, w1 = words[0]['start'], words[-1]['end']
    previous = all_words[first - 1]['end'] if first else 0
    following = all_words[last + 1]['start'] if last + 1 < len(all_words) else aligned['duration']
    a = quiet(wav, max(0, w0 - .125, min(previous, w0 - .034)), max(0, w0 - .008), max(0, w0 - .078))
    b = quiet(wav, w1 + .007, min(aligned['duration'], max(w1 + .035, min(following, w1 + .145))), w1 + .084)
    frames = max(1, math.ceil((b - a) * fps))
    end = a + frames / fps
    captions = make_captions(words, a, end, fixes, script)
    if caption_lines:
        captions = [[max(a, start), min(end, finish), text] for start, finish, text in caption_lines
                    if min(end, finish) > max(a, start)]
    return a, end, frames, captions
