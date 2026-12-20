#!/usr/bin/env python3
"""Синтез речи для голосовых сообщений Telegram.

    python3 tts.py --out voice.ogg [--ref my.wav --ref-text "…"] < text.md

Читает текст (можно Markdown) со stdin, пишет OGG/Opus — формат голосовых Telegram.

Двигатели:
  auto — qwen, если в окружении есть mlx-audio, иначе say.
  qwen — Qwen3-TTS через mlx-audio; голос берётся из референса (--ref + --ref-text).
         Без --ref — стандартный синтетический голос из voices/default.wav.
  say  — системный голос macOS: без моделей, но роботочный.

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
from pathlib import Path

BUNDLED = Path(__file__).resolve().parent / "voices" / "default.wav"
BULLETS = re.compile(r"^\s{0,3}([-*+]|\d+[.)])\s+", re.M)
EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002190-\U000021FF\U00002B00-\U00002BFF\uFE0F\u200D]"
)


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
    s = EMOJI.sub("", s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{2,}", "\n", s)
    s = s.strip()
    if len(s) > limit:                                          # режем по предложению
        cut = s[:limit]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "), cut.rfind("\n"))
        s = (cut[: end + 1] if end > limit * 0.6 else cut) + " … Дальше — текстом."
    return s


def has_mlx_audio(python: str) -> bool:
    try:
        r = subprocess.run(
            [python, "-c", "import mlx_audio.tts"], capture_output=True, timeout=60
        )
        return r.returncode == 0
    except (subprocess.SubprocessError, OSError):
        return False


def synth_qwen(text: str, ref: str | None, ref_text: str | None, model_id: str, wav_path: str) -> None:
    import numpy as np
    import soundfile as sf
    from mlx_audio.tts.utils import load_model

    if not ref:
        ref, ref_text = str(BUNDLED), (BUNDLED.with_suffix(".txt").read_text().strip() if BUNDLED.exists() else None)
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


def synth_say(text: str, wav_path: str, voice: str | None) -> None:
    if not voice:
        out = subprocess.run(["say", "-v", "?"], capture_output=True, text=True).stdout
        voice = next((ln.split()[0] for ln in out.splitlines() if "ru_RU" in ln), None)
    cmd = ["say"] + (["-v", voice] if voice else []) + ["-o", wav_path, text]
    subprocess.run(cmd, check=True, timeout=120)


def to_ogg(wav_path: str, out: str, ffmpeg: str) -> None:
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-i", wav_path, "-ar", "48000", "-ac", "1",
         "-c:a", "libopus", "-b:a", "48k", out],
        check=True, timeout=180,
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--engine", default="auto", choices=("auto", "qwen", "say"))
    ap.add_argument("--python", default=None, help="интерпретатор с mlx-audio (иначе — системный)")
    ap.add_argument("--model", default="Qwen/Qwen3-TTS-12Hz-0.6B-Base")
    ap.add_argument("--ref", default=None, help="референс голоса; без него — voices/default.wav")
    ap.add_argument("--ref-text", default=None, help="что сказано в референсе (нужен базовой модели)")
    ap.add_argument("--voice", default=None, help="голос macOS для --engine say")
    ap.add_argument("--max-chars", type=int, default=1200)
    ap.add_argument("--ffmpeg", default="ffmpeg")
    a = ap.parse_args()
    # Движок выбираем ДО чтения stdin: при перезапуске в окружение с mlx-audio
    # текст должен остаться в pipe нетронутым.
    here_has_mlx = False
    try:
        import mlx_audio.tts  # noqa: F401
        here_has_mlx = True
    except ImportError:
        pass
    if a.engine == "auto":
        a.engine = "qwen" if here_has_mlx or (a.python and has_mlx_audio(a.python)) else "say"
    if a.engine == "qwen" and not here_has_mlx and a.python and has_mlx_audio(a.python):
        os.execv(a.python, [a.python, str(Path(__file__).resolve()), *sys.argv[1:], "--engine", "qwen"])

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
    print(json.dumps({"chars": len(text), "engine": a.engine}, ensure_ascii=False))


if __name__ == "__main__":
    main()
