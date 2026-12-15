# -*- coding: utf-8 -*-
"""Аватарка бота: дом у моря (Нячанг) — солнце, волны, пальма."""
import math

from PIL import Image, ImageDraw, ImageFilter

S = 2048          # рисуем крупно и уменьшаем — так края гладкие
OUT = 512


def lerp(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


# ---------------------------------------------------------------- фон: градиент
top = (10, 74, 100)        # глубокая бирюза
bottom = (38, 184, 166)    # светлая бирюза
img = Image.new("RGB", (S, S), top)
d = ImageDraw.Draw(img)
for y in range(S):
    t = y / float(S - 1)
    # чуть диагонали: левый верх темнее, правый низ светлее
    d.line([(0, y), (S, y)], fill=lerp(top, bottom, t ** 0.85))

# ---------------------------------------------------------------- солнце
sun = Image.new("RGBA", (S, S), (0, 0, 0, 0))
sd = ImageDraw.Draw(sun)
cx, cy, r = int(S * 0.73), int(S * 0.24), int(S * 0.155)
for k in range(6):                       # мягкое свечение
    rr = int(r * (1.55 - k * 0.09))
    alpha = 18 + k * 6
    sd.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=(255, 214, 120, alpha))
sd.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 209, 102, 255))
sun = sun.filter(ImageFilter.GaussianBlur(S * 0.012))
img = Image.alpha_composite(img.convert("RGBA"), sun)
d = ImageDraw.Draw(img)

# ---------------------------------------------------------------- волны
waves = Image.new("RGBA", (S, S), (0, 0, 0, 0))
wd = ImageDraw.Draw(waves)
for i, (y0, amp, alpha) in enumerate([(0.70, 0.035, 70), (0.79, 0.030, 95), (0.88, 0.024, 130)]):
    pts = []
    for x in range(0, S + 1, 8):
        y = int(S * y0 + math.sin(x / S * math.pi * 3.0 + i * 1.1) * S * amp)
        pts.append((x, y))
    pts += [(S, S), (0, S)]
    wd.polygon(pts, fill=(255, 255, 255, alpha))
waves = waves.filter(ImageFilter.GaussianBlur(2))
img = Image.alpha_composite(img, waves)
d = ImageDraw.Draw(img)

# ---------------------------------------------------------------- дом
white = (250, 250, 247, 255)
roof = (231, 111, 81, 255)
deep = (16, 84, 110, 255)

bx0, bx1, by0, by1 = int(S * 0.30), int(S * 0.58), int(S * 0.50), int(S * 0.74)
# тень под домом
d.ellipse([bx0 - S * 0.015, by1 - S * 0.012, bx1 + S * 0.02, by1 + S * 0.022],
          fill=(6, 44, 56, 32))
# корпус
d.rounded_rectangle([bx0, by0, bx1, by1], radius=S * 0.018, fill=white)
# крыша
d.polygon([(bx0 - S * 0.035, by0 + S * 0.006),
           ((bx0 + bx1) // 2, by0 - S * 0.105),
           (bx1 + S * 0.035, by0 + S * 0.006)],
          fill=roof)
# труба
d.rounded_rectangle([bx1 - S * 0.075, by0 - S * 0.075, bx1 - S * 0.045, by0 - S * 0.015],
                    radius=S * 0.006, fill=(205, 92, 66, 255))
# дверь
dw = S * 0.075
d.rounded_rectangle([(bx0 + bx1) / 2 - dw, by1 - S * 0.115, (bx0 + bx1) / 2 + dw, by1],
                    radius=S * 0.008, fill=deep)
# окна
for wx in (bx0 + S * 0.055, bx1 - S * 0.115):
    d.rounded_rectangle([wx, by0 + S * 0.055, wx + S * 0.06, by0 + S * 0.125],
                        radius=S * 0.008, fill=(255, 209, 102, 255))
    d.rounded_rectangle([wx, by0 + S * 0.055, wx + S * 0.06, by0 + S * 0.125],
                        radius=S * 0.008, outline=deep, width=int(S * 0.006))

# ---------------------------------------------------------------- пальма
trunk = [(int(S * 0.665), int(S * 0.745))]
for t in [i / 20.0 for i in range(1, 21)]:
    x = S * 0.665 + S * 0.030 * math.sin(t * 1.3)
    y = S * 0.745 - S * 0.165 * t
    trunk.append((x, y))
for i in range(len(trunk) - 1):
    w = S * (0.017 - 0.006 * i / len(trunk))
    d.line([trunk[i], trunk[i + 1]], fill=(120, 72, 40, 255), width=int(w))

tx, ty = trunk[-1]
for ang, ln in ((-155, 0.085), (-115, 0.095), (-65, 0.095), (-25, 0.085), (200, 0.075)):
    a = math.radians(ang)
    ex, ey = tx + math.cos(a) * S * ln, ty + math.sin(a) * S * ln
    mx, my = tx + math.cos(a) * S * ln * 0.5, ty + math.sin(a) * S * ln * 0.5 - S * 0.028
    d.line([(tx, ty), (mx, my), (ex, ey)], fill=(46, 125, 50, 255), width=int(S * 0.016), joint="curve")
d.ellipse([tx - S * 0.012, ty - S * 0.012, tx + S * 0.012, ty + S * 0.012],
          fill=(46, 125, 50, 255))

# ---------------------------------------------------------------- уменьшаем
img = img.convert("RGB").resize((OUT, OUT), Image.LANCZOS)
img.save("avatar.png", "PNG")
print("avatar.png", img.size)
