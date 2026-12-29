#!/usr/bin/env python3
"""Small Pillow-backed Neumorphism widgets for the Windows launcher.

Pillow is bundled by the release workflow.  The plain-Tk fallback keeps the
launcher usable if a source installation does not have Pillow installed.
"""
from __future__ import annotations

import tkinter as tk
from pathlib import Path

BG = "#e7ebf2"
CARD = "#e7ebf2"
TEXT = "#34465e"
MUTED = "#71809a"
ACCENT = "#5b8def"
GREEN = "#3d9b78"
RED = "#c65f6b"

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageTk
except ImportError:  # pragma: no cover - fallback for minimal source installs
    Image = None
    ImageDraw = None
    ImageFilter = None
    ImageTk = None


def photo_from_file(path: Path, size: int | None = None):
    if Image is None or ImageTk is None:
        try:
            image = tk.PhotoImage(file=str(path))
            return image
        except Exception:
            return None
    image = Image.open(path).convert("RGBA")
    if size is not None:
        image.thumbnail((size, size), Image.Resampling.LANCZOS)
    return ImageTk.PhotoImage(image)


def _rounded_panel(size: tuple[int, int], radius: int = 24, pressed: bool = False, button: bool = False):
    width, height = size
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    shadow = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(shadow)
    inset = 12 if button else 18
    offset = 3 if pressed else 7
    box = (inset, inset + offset, width - inset, height - inset + offset)
    draw.rounded_rectangle(box, radius=radius, fill=(103, 119, 145, 65 if not pressed else 38))
    shadow = shadow.filter(ImageFilter.GaussianBlur(10 if button else 15))
    image = Image.alpha_composite(image, shadow)
    draw = ImageDraw.Draw(image)
    if pressed:
        box = (inset, inset + 3, width - inset, height - inset + 3)
        fill = (218, 225, 235, 255)
    else:
        box = (inset, inset, width - inset, height - inset)
        fill = (231, 235, 242, 255)
    draw.rounded_rectangle(box, radius=radius, fill=fill)
    # Dual light/shadow edges are the visual signature of neumorphism.
    draw.arc((box[0] + 2, box[1] + 2, box[2] - 2, box[3] - 2), 185, 300, fill=(255, 255, 255, 210), width=2)
    draw.arc((box[0] + 2, box[1] + 2, box[2] - 2, box[3] - 2), 5, 125, fill=(176, 188, 207, 150), width=2)
    return image


def neo_button(master: tk.Misc, text: str, command, width: int = 174, height: int = 58, accent: bool = False):
    """Create a soft-shadow button; images are retained on the widget."""
    if Image is None or ImageTk is None:
        return tk.Button(
            master, text=text, command=command, bg=CARD, fg=TEXT, activebackground="#dce3ed",
            activeforeground=TEXT, relief="flat", borderwidth=0, highlightthickness=0,
            font=("Segoe UI", 10, "bold"), cursor="hand2", padx=18, pady=10,
        )
    normal = ImageTk.PhotoImage(_rounded_panel((width, height), radius=18, button=True))
    hover = ImageTk.PhotoImage(_rounded_panel((width, height), radius=18, button=True))
    pressed = ImageTk.PhotoImage(_rounded_panel((width, height), radius=18, pressed=True, button=True))
    button = tk.Button(
        master, text=text, command=command, image=normal, compound="center",
        bg=BG, fg=TEXT if not accent else GREEN, activebackground=BG,
        activeforeground=TEXT if not accent else GREEN, relief="flat", borderwidth=0,
        highlightthickness=0, font=("Segoe UI", 10, "bold"), cursor="hand2",
    )
    button._neo_images = (normal, hover, pressed)

    def enter(_event=None):
        if button.cget("state") != "disabled":
            button.configure(image=hover)

    def leave(_event=None):
        button.configure(image=normal)

    def press(_event=None):
        if button.cget("state") != "disabled":
            button.configure(image=pressed)

    def release(_event=None):
        button.configure(image=hover if button.winfo_containing(button.winfo_pointerx(), button.winfo_pointery()) is button else normal)

    button.bind("<Enter>", enter)
    button.bind("<Leave>", leave)
    button.bind("<ButtonPress-1>", press)
    button.bind("<ButtonRelease-1>", release)
    return button


def background_image(width: int = 960, height: int = 650):
    """Render the two soft cards behind the fixed launcher layout."""
    if Image is None or ImageTk is None:
        return None
    image = Image.new("RGBA", (width, height), BG)
    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(shadow)
    for box in ((28, 104, width - 28, 352), (28, 372, width - 28, 568)):
        draw.rounded_rectangle((box[0], box[1] + 9, box[2], box[3] + 9), radius=28, fill=(103, 119, 145, 52))
    shadow = shadow.filter(ImageFilter.GaussianBlur(17))
    image = Image.alpha_composite(image, shadow)
    draw = ImageDraw.Draw(image)
    for box in ((28, 104, width - 28, 352), (28, 372, width - 28, 568)):
        draw.rounded_rectangle(box, radius=28, fill=CARD)
        draw.arc((box[0] + 3, box[1] + 3, box[2] - 3, box[3] - 3), 185, 300, fill="#f8fafc", width=2)
        draw.arc((box[0] + 3, box[1] + 3, box[2] - 3, box[3] - 3), 5, 125, fill="#c5cfdd", width=2)
    return ImageTk.PhotoImage(image)
