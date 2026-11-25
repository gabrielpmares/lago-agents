#!/usr/bin/env python3
"""The personas' faces for the phone app, from the desktop's, so there is one drawing of each:
Lago's, Chip's and Atlas's pixel sprites (lago/ui/crew/), copied as bitmaps. Run it after
changing a face:

    python3 persona-faces.py

Each face is a resting frame plus the frames the app swaps in on its own (PersonaFace.kt):
eyes shut (a blink), mouth open or window lit (talking), Chip's bulb lit (thinking).
"""
from pathlib import Path

HERE = Path(__file__).resolve().parent
CREW = HERE.parent / "lago" / "ui" / "crew"
OUT = HERE / "app" / "src" / "main" / "res" / "drawable"
BITMAPS = HERE / "app" / "src" / "main" / "res" / "drawable-nodpi"
# The sprites' frames: (file in ui/crew, the layer PersonaFace.kt shows).
SPRITE = {"lago": (("lago.png", "face"), ("lago-blink.png", "shut"), ("lago-talk.png", "talk")),
          "chip": (("chip.png", "face"), ("chip-blink.png", "shut"), ("chip-talk.png", "talk"), ("chip-bulb.png", "bulb")),
          "atlas": (("atlas.png", "face"), ("atlas-talk.png", "glow"))}


def main():
    BITMAPS.mkdir(exist_ok=True)
    for old in OUT.glob("persona_*.xml"):  # the flat drawings the faces used to be
        old.unlink()
    for persona, frames in SPRITE.items():
        for old in BITMAPS.glob(f"persona_{persona}_*.png"):
            old.unlink()
        for name, layer in frames:
            target = BITMAPS / f"persona_{persona}_{layer}.png"
            target.write_bytes((CREW / name).read_bytes())
            print(target.relative_to(HERE))


if __name__ == "__main__":
    main()
