#!/usr/bin/env python3
"""Рендер LaTeX-формулы в PNG для Telegram (matplotlib mathtext, без TeX).

Вызов: python3 render_formula.py <out.png>   (LaTeX — на stdin)
Сложные окружения (aligned, cases, gather…) разворачиваются в строки.
Если mathtext не понимает формулу — выход с кодом 1, вызывающий шлёт текст.
"""
import re
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

out = sys.argv[1]
latex = sys.stdin.read().strip()
latex = re.sub(r"\\(begin|end)\{[a-zA-Z*]+\}", "", latex)
latex = latex.replace("\\displaystyle", "")
lines = [re.sub(r"(?<!\\)&", "", ln).strip() for ln in re.split(r"\\\\", latex)]
lines = [ln for ln in lines if ln]
if not lines:
    sys.exit(1)
# mathtext не знает \text и \operatorname
lines = [re.sub(r"\\(text|operatorname|mathrm)\{", r"\\mathrm{", ln) for ln in lines]
lines = [re.sub(r"\\lVert|\\rVert|\\Vert", r"\\|", ln) for ln in lines]
lines = [re.sub(r"\\lvert|\\rvert", "|", ln) for ln in lines]
lines = [ln.replace("\\mbox", "\\mathrm") for ln in lines]

fig = plt.figure(figsize=(0.01, 0.01))
step = 0.9
for i, ln in enumerate(lines):
    fig.text(0.5, -i * step, f"${ln}$", ha="center", va="center", fontsize=17, color="#111111")
try:
    fig.savefig(out, dpi=220, bbox_inches="tight", pad_inches=0.14, facecolor="white")
except Exception as e:  # noqa: BLE001
    print(f"mathtext: {e}", file=sys.stderr)
    sys.exit(1)
