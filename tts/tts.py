#!/usr/bin/env python3
"""Синтез речи для голосовых сообщений Telegram.

    python3 tts.py --out voice.ogg [--ref my_voice.wav] [--engine qwen|say] < text.md

Читает текст (можно Markdown) со stdin, пишет OGG/Opus — формат голосовых Telegram.
Двигатели:
  qwen — Qwen3-TTS через mlx-audio (нужен venv с mlx-audio и модель в кэше HF);
         с --ref и --ref-text клонирует голос по референсу (3–20 с чистой речи).
  say  — системный голос macOS: мгновенно, без моделей, но роботичный.
Код, таблицы и формулы не читаются — только связный текст.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

BULLETS = re.compile(r"^\s{0,3}([-*+]|\d+[.)])\s+", re.M)


def plain(md: str, limit: int) -> str:
    """Markdown → текст для чтения: без кода, таблиц, формул, разметки и эмодзи."""
    s = re.sub(r"```.*?```", " ", md, flags=re.S)               # блоки кода
    s = re.sub(r"\$\$.*?\$\$", " ", s, flags=re.S)              # выставочные формулы
    s = re.sub(r"\\\[.*?\\\]", " ", s, flags=re.S)
    s = re.sub(r"(?<![\w\\])\$[^\$\n]+?\$", " ", s)             # формулы в строке
    s = "\n".join(ln for ln in s.split("\n") if not ln.lstrip().startswith("|"))  # таблицы
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", s)                 # картинки
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)              # ссылки → текст
    s = re.sub(r"^\s{0,3}#{1,6}\s+", "", s, flags=re.M)         # заголовки
    s = re.sub(r"^\s{0,3}>\s?", "", s, flags=re.M)              # цитаты
    s = BULLETS.sub("", s)                                      # маркеры списков
    s = re.sub(r"(\*\*|__|~~|==|`+|\|\|)", "", s)               # выделения
    s = re.sub(r"^\s*([-*_]\s*){3,}$", "", s, flags=re.M)       # линии ---
    s = re.sub(r"<[^>]+>", " ", s)                              # HTML-теги
    s = re.sub(r"[#*_`]", "", s)
    emoji = re.compile("[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002190-\U000021FF\U00002B00-\U00002BFF\uFE0F\u200D]")
    s = emoji.sub("", s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{2,}", "\n", s)
    s = s.strip()
    if len(s) > limit:                                          # режем по предложению
        cut = s[:limit]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "), cut.rfind("\n"))
        s = (cut[:end + 1] if end > limit * 0.6 else cut) + " …Дальше — текстом."
    return s


def synth_qwen(text: str, ref: str | None, ref_text: str | None, model_id: str, wav_path: str) -> str:
    import numpy as np
    import soundfile as sf
    from mlx_audio.tts.utils import load_model

    model = load_model(model_id)
    kwargs = {"ref_audio": ref, "ref_text": ref_text} if ref else {}
    chunks, rate = [], None
    for seg in model.generate(text, voice="", split_pattern="\n", **kwargs):
        audio = getattr(seg, "audio", None)
        if audio is None:
            continue
        a = np.asarray(audio, dtype=np.float32).reshape(-1)
        rate = getattr(seg, "sample_rate", None) or rate
        chunks.append(a)
    if not chunks:
        raise SystemExit("qwen: пустая генерация")
    pause = np.zeros(int(rate * 0.25), dtype=np.float32)
    audio = chunks[0]
    for a in chunks[1:]:
        audio = np.concatenate([audio, pause, a])
    peak = float(np.max(np.abs(audio))) or 1.0
    sf.write(wav_path, audio / peak * 0.95, rate)
    return wav_path


def synth_say(text: str, wav_path: str, voice: str | None) -> str:
    if not voice:
        out = subprocess.run(["say", "-v", "?"], capture_output=True, text=True).stdout
        voice = next((ln.split()[0] for ln in out.splitlines() if "ru_RU" in ln), None)
    cmd = ["say"] + (["-v", voice] if voice else []) + ["-o", wav_path, text]
    subprocess.run(cmd, check=True, timeout=120)
    return wav_path


def to_ogg(wav_path: str, out: str, ffmpeg: str) -> None:
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-i", wav_path, "-ar", "48000", "-ac", "1",
         "-c:a", "libopus", "-b:a", "48k", out],
        check=True, timeout=180,
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--ref", default=None, help="референс голоса (wav) для клона")
    ap.add_argument("--ref-text", default=None, help="что сказано в референсе (нужен базовой модели)")
    ap.add_argument("--engine", default="qwen", choices=("qwen", "say"))
    ap.add_argument("--model", default="Qwen/Qwen3-TTS-12Hz-0.6B-Base")
    ap.add_argument("--voice", default=None, help="голос macOS для --engine say")
    ap.add_argument("--max-chars", type=int, default=1200)
    ap.add_argument("--ffmpeg", default="ffmpeg")
    a = ap.parse_args()
    text = plain(sys.stdin.read(), a.max_chars)
    if not text:
        sys.exit("нечего читать: в тексте только код, таблицы или формулы")
    with tempfile.TemporaryDirectory() as tmp:
        wav = os.path.join(tmp, "tts.wav")
        if a.engine == "qwen":
            synth_qwen(text, a.ref, a.ref_text, a.model, wav)
        else:
            synth_say(text, wav, a.voice)
        to_ogg(wav, a.out, a.ffmpeg)
    print(json.dumps({"chars": len(text)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
