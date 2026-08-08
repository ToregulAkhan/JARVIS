#!/usr/bin/env python3
"""Одноразовый скрипт рефакторинга стилей jarvis.html.

Заменяет произвольные px внутри <style>…</style> на переменные из :root
(--radius-*, --space-*, --fs-*). Остальную часть файла (JS, HTML inline)
НЕ ТРОГАЕТ. После выполнения этот скрипт можно удалить.
"""
import re
import sys

PATH = r"c:\Users\Zenbook\Desktop\trading_ai_assistant_3\app\static\jarvis.html"

with open(PATH, encoding="utf-8") as f:
    src = f.read()

# Вырезаем только блок <style>…</style>.
m = re.search(r"(<style>)(.*?)(</style>)", src, re.S)
if not m:
    sys.exit("block <style> not found")
head, body, tail = m.start(1), m.start(2), m.start(3)
style = src[body:tail]

# ── Справочники замен ────────────────────────────────────────────────────────
# font-size: 10/11/9.5 → var(--fs-*) . 11px по семантике «вторичный, но читаемый»
# чуть крупнее совсем мелких подписей, 10px → fs-xs.
FONT = {
    "9.5px": "var(--fs-xs)",
    "10px":  "var(--fs-xs)",
    "11px":  "var(--fs-sm)",
    "12px":  "var(--fs-xs)",
    "13px":  "var(--fs-sm)",
    "14px":  "var(--fs-base)",
    "15px":  "var(--fs-md)",
}

# border-radius — по значению (px). 50% и 1px (декораративные) не трогаем.
RADIUS = {
    "3px":  "var(--radius-sm)",
    "4px":  "var(--radius-sm)",
    "5px":  "var(--radius-sm)",
    "6px":  "var(--radius-sm)",
    "8px":  "var(--radius-md)",
    "10px": "var(--radius-md)",
    "11px": "var(--radius-md)",
    "16px": "var(--radius-lg)",
}

# gap / padding / margin — одна шкала. Округление до ближайшего шага,
# красивые границы 0/1/2/3/5px → space-1(4px), крупные (32+ и 0) оставляем как есть,
# это уже не «микро-интерфейсная точность», а осмысленные размеры.
SPACE = {
    "2px":  "var(--space-1)",
    "3px":  "var(--space-1)",
    "5px":  "var(--space-1)",
    "6px":  "var(--space-2)",
    "8px":  "var(--space-2)",
    "10px": "var(--space-3)",
    "11px": "var(--space-3)",
    "13px": "var(--space-3)",
    "14px": "var(--space-4)",
}

# Сколько замен сделано (для отчёта).
counts = {"font-size": 0, "radius": 0, "space": 0, "line-height added": 0}

def sub_count(dic, key, text, pat):
    def repl(m):
        val = m.group(2)
        if val not in dic:
            return m.group(0)
        counts[key] += 1
        return m.group(1) + dic[val]
    return re.sub(pat, repl, text)

# font-size: <N>px
style = sub_count(FONT, "font-size", style,
                  r"(font-size:\s*)(\d+(?:\.\d+)?px)")

# border-radius: <N>px   (не трогаем 50% / 1px)
style = sub_count(RADIUS, "radius", style,
                  r"(border-radius:\s*)(\d+px)")

# gap / padding / margin (single value): gap: Npx, padding: Npx, margin-bottom: Npx, ...
# ТОЛЬКО одиночные значения, НЕ сокращения вроде padding: Xpx Ypx (те обособленно ниже).
single_box = r"((?:gap|padding|margin(?:-[a-z]+)?):\s*)(\d+px)(?=\s*[;}\n/])"
style = sub_count(SPACE, "space", style, single_box)

# Сокращённые формы padding/margin с несколькими числами: padding: 10px 11px;
# Заменяем каждую Npx внутри такого объявления, но только значения ≤16px
# (большие вроде 184px (margin-left sidebar) и 38px — осмысленные, не микро).
def expand_shorthand(m):
    prefix = m.group(1)
    nums = re.findall(r"(\d+px)", m.group(0))
    out = m.group(0)
    for n in nums:
        v = int(n.replace("px", ""))
        if n in SPACE:
            counts["space"] += 1
            out = out.replace(n, SPACE[n], 1)
    return out

shorthand = r"((?:padding|margin)(?:-[a-z]+)?:\s*[^;]+;)"
style = re.sub(shorthand, expand_shorthand, style)

# ── Плотность дашборда: line-height у плотных текстовых блоков ────────────────
# Вставляем line-height в уже существующие правила, где он явно мал (1.1–1.2).
def add_line_height(sel, lh, css):
    pat = re.compile(r"(%s\s*\{[^}]*?)(\n\s*\})" % re.escape(sel), re.S)
    def repl(m):
        counts["line-height added"] += 1
        return m.group(1) + "\n    line-height: %s;\n  }" % lh
    return pat.sub(repl, css)

for sel in (".stats-block", ".best-time", ".dash-trades-table", ".data-table"):
    style = add_line_height(sel, "1.4", style)

# Пересобираем файл.
new_src = src[:body] + style + src[tail:]
with open(PATH, "w", encoding="utf-8") as f:
    f.write(new_src)

print("OK замен: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
