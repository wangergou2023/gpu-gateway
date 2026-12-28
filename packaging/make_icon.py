#!/usr/bin/env python3
"""生成桌面程序 / 安装包图标。

源图案与前端侧栏 logo 相同：蓝色圆角方块 + 白色芯片。
生成多尺寸 ICO，供 PyInstaller 和 Inno Setup 共用。

    python packaging/make_icon.py
"""

from __future__ import annotations

import pathlib
import sys

from PIL import Image, ImageDraw

HERE = pathlib.Path(__file__).resolve().parent
OUT_DIR = HERE / "assets"
S = 1024
SCALE = S / 24.0


def _gradient_square() -> Image.Image:
    image = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gradient = Image.new("RGBA", (S, S))
    pixels = gradient.load()
    start = (76, 141, 255)
    end = (37, 99, 235)
    for y in range(S):
        for x in range(S):
            t = (x + y) / (2 * (S - 1))
            pixels[x, y] = (
                round(start[0] + (end[0] - start[0]) * t),
                round(start[1] + (end[1] - start[1]) * t),
                round(start[2] + (end[2] - start[2]) * t),
                255,
            )
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle((64, 64, S - 64, S - 64), radius=220, fill=255)
    image.paste(gradient, (0, 0), mask)
    return image


def _draw_chip(image: Image.Image) -> None:
    draw = ImageDraw.Draw(image)
    white = (255, 255, 255, 255)
    stroke = round(1.6 * SCALE)
    radius = round(1.8 * SCALE)

    # 芯片本体
    x0, y0, x1, y1 = (7.5 * SCALE, 7.5 * SCALE, 16.5 * SCALE, 16.5 * SCALE)
    draw.rounded_rectangle((x0, y0, x1, y1), radius=radius, outline=white, width=stroke)

    # 八个引脚：从 4 到 7.5 / 从 16.5 到 20
    inner = 7.5 * SCALE
    outer = 4.0 * SCALE
    cap = stroke // 2
    for pos in (10.0, 14.0):
        c = round(pos * SCALE)
        for a, b in ((outer, inner), (S - outer, S - inner)):
            draw.line((c, a, c, b), fill=white, width=stroke)
            draw.ellipse((c - cap, a - cap, c + cap, a + cap), fill=white)
            draw.line((a, c, b, c), fill=white, width=stroke)
            draw.ellipse((a - cap, c - cap, a + cap, c + cap), fill=white)


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    image = _gradient_square()
    _draw_chip(image)

    png_path = OUT_DIR / "gpu-gateway.png"
    image.resize((512, 512), Image.Resampling.LANCZOS).save(png_path)

    sizes = [256, 128, 64, 48, 32, 24, 16]
    frames = [image.resize((size, size), Image.Resampling.LANCZOS) for size in sizes]
    ico_path = OUT_DIR / "gpu-gateway.ico"
    frames[0].save(
        ico_path,
        format="ICO",
        sizes=[(size, size) for size in sizes],
        append_images=frames[1:],
    )
    print(f"icon: {ico_path}")
    print(f"png:  {png_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
