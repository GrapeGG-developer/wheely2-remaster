#!/usr/bin/env python3
"""Generate application icons from the user-supplied source artwork."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "icons"
OUT.mkdir(parents=True, exist_ok=True)
CAR = Path("/home/user/uploads/image-7.png")
GEM = Path("/home/user/uploads/Group 11.png")


def rounded_background(size: int) -> Image.Image:
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((8, 8, size - 9, size - 9), radius=size // 5, fill=(229, 234, 242, 255))
    # Soft top-left highlight and bottom-right shade, kept subtle for a
    # neumorphic icon rather than a flat default application icon.
    highlight = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    hd = ImageDraw.Draw(highlight)
    hd.ellipse((-size // 3, -size // 3, size, size), fill=(255, 255, 255, 70))
    highlight = highlight.filter(ImageFilter.GaussianBlur(size // 12))
    image = Image.alpha_composite(image, highlight)
    return image


def make_icon(source: Path, destination: str, car: bool = False) -> None:
    size = 512
    image = rounded_background(size)
    art = Image.open(source).convert("RGBA")
    art.thumbnail((int(size * (0.78 if car else 0.72)),) * 2, Image.Resampling.LANCZOS)
    if car:
        # Give the small supplied car image a clean, centered presentation.
        art = art.resize((int(art.width * 1.7), int(art.height * 1.7)), Image.Resampling.LANCZOS)
        art.thumbnail((int(size * 0.82),) * 2, Image.Resampling.LANCZOS)
    x = (size - art.width) // 2
    y = (size - art.height) // 2
    shadow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.ellipse((x + 25, y + art.height - 15, x + art.width - 25, y + art.height + 35), fill=(80, 95, 120, 85))
    shadow = shadow.filter(ImageFilter.GaussianBlur(18))
    image = Image.alpha_composite(image, shadow)
    image.alpha_composite(art, (x, y))
    image.save(OUT / f"{destination}.png")
    image.save(OUT / f"{destination}.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256), (512, 512)])


if __name__ == "__main__":
    if not CAR.is_file() or not GEM.is_file():
        raise SystemExit("Supplied icon source images are missing")
    make_icon(CAR, "wheely", car=True)
    make_icon(GEM, "gem")
    make_icon(GEM, "updater")
    print(f"Icons written to {OUT}")
