"""Builds the member ID card from the club's template image.

Everything printed on the card comes from the member's registered information. Positions live in
assets/card/layout.json, so a new template only needs a new image and updated numbers.
"""
from __future__ import annotations

import io
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

try:  # optional: lets iPhone HEIC photos be read if `pip install pillow-heif` was done
    from pillow_heif import register_heif_opener

    register_heif_opener()
except Exception:  # noqa: BLE001
    pass

ASSETS = Path(__file__).resolve().parent.parent / "assets"
CARD_DIR = ASSETS / "card"
FONT_DIR = ASSETS / "fonts"
FONTS = {
    "regular": ("OpenSans[wdth,wght].ttf", "Regular"),
    "bold": ("OpenSans[wdth,wght].ttf", "Bold"),
    "bold_italic": ("OpenSans-Italic[wdth,wght].ttf", "Bold Italic"),
}
MAX_PHOTO_BYTES = 8 * 1024 * 1024
MIN_PHOTO_SIDE = 200
Image.MAX_IMAGE_PIXELS = 50_000_000  # refuse decompression bombs


class CardError(Exception):
    """A problem the member can fix (wrong file, too small, ...). The message is safe to show."""


@dataclass
class CardData:
    name: str
    email: str
    id_no: str
    join_date: str
    verified: bool
    title: str
    role: str


def load_layout(path: Path | None = None) -> dict:
    return json.loads((path or CARD_DIR / "layout.json").read_text(encoding="utf-8"))


def _font(style: str, size: int) -> ImageFont.FreeTypeFont:
    file, variation = FONTS[style]
    font = ImageFont.truetype(str(FONT_DIR / file), size)
    font.set_variation_by_name(variation)
    return font


def _fit(text: str, style: str, size: int, min_size: int, max_width: int):
    """Largest font that fits; as a last resort the text is shortened with an ellipsis."""
    for s in range(size, min_size - 1, -1):
        font = _font(style, s)
        if font.getlength(text) <= max_width:
            return text, font
    font = _font(style, min_size)
    while len(text) > 1 and font.getlength(text + "…") > max_width:
        text = text[:-1]
    return text.rstrip() + "…", font


def _cover(img: Image.Image, box) -> None:
    """Erase old template text by filling with the average colour just outside the box."""
    x0, y0, x1, y1 = box
    w, h = img.size
    px = img.load()
    samples = []
    for x in range(x0, x1, 4):
        for y in (y0 - 2, y1 + 1):
            samples.append(px[min(max(x, 0), w - 1), min(max(y, 0), h - 1)])
    for y in range(y0, y1, 4):
        for x in (x0 - 2, x1 + 1):
            samples.append(px[min(max(x, 0), w - 1), min(max(y, 0), h - 1)])
    colour = tuple(sum(c[i] for c in samples) // len(samples) for i in range(3))
    ImageDraw.Draw(img).rectangle([x0, y0, x1, y1], fill=colour)


def _title_lines(text: str, style: str, size: int, min_size: int, max_width: int):
    words = text.split()
    best = [text]
    if len(words) > 1:
        probe = _font(style, size)
        splits = [(" ".join(words[:i]), " ".join(words[i:])) for i in range(1, len(words))]
        best = list(min(splits, key=lambda p: max(probe.getlength(p[0]), probe.getlength(p[1]))))
    for s in range(size, min_size - 1, -1):
        font = _font(style, s)
        if all(font.getlength(line) <= max_width for line in best):
            return best, font
    font = _font(style, min_size)
    return [_fit(line, style, min_size, min_size, max_width)[0] for line in best], font


def barcode_modules(value: str) -> str | None:
    try:
        import barcode

        return barcode.get("code128", value).build()[0]
    except Exception:  # noqa: BLE001 - a missing barcode must never block the card
        return None


def prepare_photo(raw: bytes) -> bytes:
    """Validate an uploaded photo and return a clean, upright, size-limited JPEG."""
    if len(raw) > MAX_PHOTO_BYTES:
        raise CardError("That photo is too large. Please use one under 8 MB.")
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, ValueError) as exc:
        raise CardError("I couldn't read that as a photo. Please send a JPEG or PNG image. "
                        "(On iPhone, a screenshot or a photo saved as 'Most Compatible' always works.)") from exc
    img = ImageOps.exif_transpose(img)
    if min(img.size) < MIN_PHOTO_SIDE:
        raise CardError("That photo is too small. Please send one at least 200 pixels wide and tall.")
    if img.mode in ("RGBA", "LA", "P"):
        background = Image.new("RGB", img.size, (255, 255, 255))
        rgba = img.convert("RGBA")
        background.paste(rgba, mask=rgba.split()[-1])
        img = background
    img = img.convert("RGB")
    img.thumbnail((1200, 1200))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=88)
    return out.getvalue()


def join_date_text(iso: str | None, tz_name: str = "Asia/Manila") -> str:
    if not iso:
        return "—"
    moment = datetime.fromisoformat(iso)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    try:
        from zoneinfo import ZoneInfo

        moment = moment.astimezone(ZoneInfo(tz_name))
    except Exception:  # noqa: BLE001
        pass
    return f"{moment.day} {moment:%b %Y}"


def render_card(data: CardData, photo_jpeg: bytes | None, layout: dict | None = None) -> bytes:
    layout = layout or load_layout()
    img = Image.open(CARD_DIR / layout["template"]).convert("RGB")
    draw = ImageDraw.Draw(img)

    # club title, next to the logo
    t = layout["title"]
    _cover(img, t["cover"])
    lines, font = _title_lines(data.title, "bold_italic", t["size"], t["min_size"], t["max_width"])
    baselines = t["baselines"] if len(lines) == 2 else [t["single_baseline"]]
    for line, base in zip(lines, baselines):
        draw.text((t["x"], base), line, font=font, fill=tuple(t["color"]), anchor="ls")

    # member name (replaces the "NAME:" label) and role label
    for key, style, text in (("name", "bold", data.name), ("role", "regular", data.role)):
        spec = layout[key]
        _cover(img, spec["cover"])
        shown, font = _fit(text, style, spec["size"], spec["min_size"], spec["max_width"])
        draw.text((spec["x"], spec["baseline"]), shown, font=font, fill=tuple(spec["color"]), anchor="ls")

    # the four information lines
    fs = layout["field_style"]
    values = {"id_no": data.id_no, "email": data.email, "join_date": data.join_date, "verified": "Yes" if data.verified else "No"}
    for key, baseline in layout["fields"].items():
        shown, font = _fit(values[key], "regular", fs["size"], fs["min_size"], fs["max_width"])
        draw.text((fs["x"], baseline), shown, font=font, fill=tuple(fs["color"]), anchor="ls")

    # barcode of the RED EYE ID (replaces the template's sample barcode)
    b = layout["barcode"]
    _cover(img, b["cover"])
    modules = barcode_modules(data.id_no)
    if modules:
        for i, m in enumerate(modules):
            if m == "1":
                x = b["x"] + i * b["module_px"]
                draw.rectangle([x, b["y"], x + b["module_px"] - 1, b["y"] + b["height"]], fill=(0, 0, 0))

    # member photo
    if photo_jpeg:
        x0, y0, x1, y1 = layout["photo"]["box"]
        photo = Image.open(io.BytesIO(photo_jpeg)).convert("RGB")
        photo = ImageOps.fit(photo, (x1 - x0, y1 - y0), Image.LANCZOS, centering=tuple(layout["photo"]["centering"]))
        img.paste(photo, (x0, y0))

    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


def sample_photo() -> bytes:
    """A neutral stand-in photo for previews."""
    img = Image.new("RGB", (600, 600), (205, 212, 222))
    d = ImageDraw.Draw(img)
    d.ellipse([200, 110, 400, 330], fill=(150, 160, 175))
    d.ellipse([90, 350, 510, 800], fill=(150, 160, 175))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()
