#!/usr/bin/env python3
"""The Lago Agents icon and logo, everywhere, from Lago's pixel sprite (lago/ui/crew/lago.png,
made with PixelLab; crew.py). Each pixel becomes a square, so the icon stays crisp at any size
and keeps the file formats everything already reads. Run it after changing his sprite:

    python3 android/app-icons.py

It writes:
- lago/ui/lago-agents-icon.svg: the app's logo, the window and favicon icon, the Linux menu
  icon and (via install.sh) the macOS app icon: Lago on a dark rounded tile.
- android/.../drawable/ic_launcher_foreground.xml: the phone's launcher icon (on @color/icon_bg).
- android/.../drawable/ic_notification_art.xml and ic_stat_lago.xml: Lago in one colour for
  themed icons and the status bar: his light parts (helmet, eyes, smile) white, the dark visor
  and outline left out, so he reads as a face.
"""
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SPRITE = ROOT / "lago" / "ui" / "crew" / "lago.png"
LOGO = ROOT / "lago" / "ui" / "lago-agents-icon.svg"
DRAWABLE = HERE / "app" / "src" / "main" / "res" / "drawable"
LIGHT = 90  # luminance above which a pixel counts as one of his light parts


def pixels():
    """{colour: [(x, y, run length)]} for the sprite cropped to its drawing, and its size."""
    image = Image.open(SPRITE).convert("RGBA")
    image = image.crop(image.getbbox())
    runs = {}
    for y in range(image.height):
        x = 0
        while x < image.width:
            colour = image.getpixel((x, y))
            if colour[3] < 128:
                x += 1
                continue
            start = x
            while x < image.width and image.getpixel((x, y)) == colour:
                x += 1
            runs.setdefault(colour[:3], []).append((start, y, x - start))
    return runs, image.size


def light(colour):
    r, g, b = colour
    return 0.2126 * r + 0.7152 * g + 0.0722 * b > LIGHT


def path_data(runs):
    return "".join(f"M{x},{y}h{n}v1h{-n}z" for x, y, n in runs)


def hex_colour(colour, android=False):
    text = "".join(f"{c:02X}" for c in colour)
    return f"#FF{text}" if android else f"#{text}"


def logo(runs, size):
    width, height = size
    scale = 168 / max(width, height)  # the drawing fills most of the 224-unit tile
    x0, y0 = 128 - width * scale / 2, 128 - height * scale / 2
    paths = "\n".join(f'    <path fill="{hex_colour(c)}" d="{path_data(r)}"/>' for c, r in runs.items())
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256" viewBox="0 0 256 256" shape-rendering="crispEdges">\n'
            "  <!-- Lago, the host of the crew. Made by android/app-icons.py from lago/ui/crew/lago.png. -->\n"
            '  <defs>\n    <linearGradient id="bg" x1="0" y1="0" x2="0" y2="1">\n'
            '      <stop offset="0" stop-color="#1c1f23"/>\n      <stop offset="1" stop-color="#0f1012"/>\n'
            "    </linearGradient>\n  </defs>\n"
            '  <rect x="16" y="16" width="224" height="224" rx="52" fill="url(#bg)" shape-rendering="geometricPrecision"/>\n'
            f'  <g transform="translate({x0:g} {y0:g}) scale({scale:g})">\n{paths}\n  </g>\n</svg>\n')


def vector(runs, size, viewport, fit, note, colour=None):
    """An Android vector drawable of the sprite, `fit` units wide/high, centred in `viewport`."""
    width, height = size
    scale = fit / max(width, height)
    tx, ty = (viewport - width * scale) / 2, (viewport - height * scale) / 2
    if colour:
        merged = [run for c, r in runs.items() if light(c) for run in r]
        body = f'        <path android:fillColor="{colour}" android:pathData="{path_data(merged)}" />'
    else:
        body = "\n".join(f'        <path android:fillColor="{hex_colour(c, True)}" android:pathData="{path_data(r)}" />'
                         for c, r in runs.items())
    dp = 108 if viewport == 108 else 24
    return ('<?xml version="1.0" encoding="utf-8"?>\n'
            f"<!-- {note} Made by android/app-icons.py from lago/ui/crew/lago.png. -->\n"
            '<vector xmlns:android="http://schemas.android.com/apk/res/android"\n'
            f'    android:width="{dp}dp" android:height="{dp}dp"\n'
            f'    android:viewportWidth="{viewport}" android:viewportHeight="{viewport}">\n'
            f'    <group android:scaleX="{scale:.4f}" android:scaleY="{scale:.4f}" '
            f'android:translateX="{tx:.2f}" android:translateY="{ty:.2f}">\n{body}\n    </group>\n</vector>\n')


def main():
    runs, size = pixels()
    LOGO.write_text(logo(runs, size))
    # Launcher icons are 108 units with a safe circle of 66 in the middle: he fits inside it.
    outputs = {
        DRAWABLE / "ic_launcher_foreground.xml": vector(runs, size, 108, 58, "The Lago Agents mark: Lago, the host of the crew."),
        DRAWABLE / "ic_notification_art.xml": vector(runs, size, 108, 58, "Lago in one colour, for themed icons.", "#FFFFFFFF"),
        DRAWABLE / "ic_stat_lago.xml": vector(runs, size, 24, 22, "Lago in one colour, for the status bar.", "#FFFFFFFF"),
    }
    for target, text in outputs.items():
        target.write_text(text)
    for target in (LOGO, *outputs):
        print(target.relative_to(ROOT))


if __name__ == "__main__":
    main()
