"""Illustrated pickle-jar pictures for the demo catalogue (used by `manage.py seed_demo`).

Drawn with Pillow only, in the style of the home-page hero jar (templates/includes/hero_art.html):
a round jar filled with the pickle's colour, a red polka-dot cloth cover tied with string, and a
cream label with the pickle's name, on a cream background with a soft shadow. Everything is drawn
at twice the final size and scaled down, because ImageDraw shapes are not antialiased.

Pillow APIs: ImageDraw (https://pillow.readthedocs.io/en/stable/reference/ImageDraw.html),
ImageFont.truetype/load_default (https://pillow.readthedocs.io/en/stable/reference/ImageFont.html),
ImageFilter.GaussianBlur (https://pillow.readthedocs.io/en/stable/reference/ImageFilter.html),
Image.alpha_composite/paste/resize (https://pillow.readthedocs.io/en/stable/reference/Image.html),
text anchors (https://pillow.readthedocs.io/en/stable/handbook/text-anchors.html).
"""

import math
import random
from io import BytesIO

from PIL import Image, ImageDraw, ImageFilter, ImageFont

CREAM = (251, 246, 236)
INK = (35, 33, 30)
WHITE = (255, 255, 255)
STRING = (122, 90, 51)
# Cloth covers: (cloth, shaded skirt, dots). Red is the brand look; red-bodied jars get a
# contrasting cloth so the cover does not melt into the pickle.
CLOTHS = {
    "red": ((184, 58, 44), (160, 46, 34), (251, 246, 236)),
    "green": ((63, 107, 47), (47, 82, 34), (251, 246, 236)),
    "mustard": ((229, 184, 75), (204, 156, 52), (184, 58, 44)),
}
LABEL = (255, 251, 241)
LABEL_ACCENT = (184, 58, 44)
RING = (229, 184, 75)
SEED = (74, 48, 28)

# Bold serif fonts, most elegant first. Bare file names are looked up by Pillow in the system
# font folders; when none exists (for example in a slim Docker image) Pillow's own font is used.
SERIF_FONTS = [
    "/usr/share/fonts/truetype/liberation2/LiberationSerif-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSerifBold.ttf",
    "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
    "/Library/Fonts/Georgia Bold.ttf",
    "C:/Windows/Fonts/georgiab.ttf",
    "LiberationSerif-Bold.ttf",
    "DejaVuSerif-Bold.ttf",
]
SANS_FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "DejaVuSans-Bold.ttf",
]

# Outlines copied from the hero SVG (viewBox units): a start point, then cubic ("C") or
# quadratic ("Q") Bezier segments and straight lines ("L").
JAR = ((176, 136), [
    ("C", (176, 160), (132, 168), (124, 214)),
    ("C", (114, 270), (128, 338), (160, 376)),
    ("Q", (166, 384), (178, 384)),
    ("L", (262, 384)),
    ("Q", (274, 384), (280, 376)),
    ("C", (312, 338), (326, 270), (316, 214)),
    ("C", (308, 168), (264, 160), (264, 136)),
])  # fmt: skip
CLOTH_DOME = ((170, 141), [
    ("C", (160, 116), (182, 88), (220, 88)),
    ("C", (258, 88), (280, 116), (270, 141)),
])  # fmt: skip
CLOTH_DOTS = [
    (194, 108, 3.4), (220, 98, 3.4), (246, 108, 3.4), (182, 128, 3.4), (208, 122, 3.4),
    (234, 122, 3.4), (259, 128, 3.4), (166, 162, 3), (190, 158, 3), (214, 160, 3),
    (238, 158, 3), (262, 160, 3), (283, 164, 3),
]  # fmt: skip


def _font(candidates, size):
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _mix(colour, other, amount):
    """Blend `amount` (0..1) of `other` into `colour`."""
    return tuple(round(c + (o - c) * amount) for c, o in zip(colour, other, strict=True))


def _luminance(colour):
    r, g, b = colour
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255


def _bezier(points, steps):
    """Points along a quadratic or cubic Bezier curve, excluding the start point."""
    result = []
    for i in range(1, steps + 1):
        t = i / steps
        if len(points) == 3:
            weights = ((1 - t) ** 2, 2 * (1 - t) * t, t**2)
        else:
            weights = ((1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t**2, t**3)
        x = sum(w * p[0] for w, p in zip(weights, points, strict=True))
        y = sum(w * p[1] for w, p in zip(weights, points, strict=True))
        result.append((x, y))
    return result


def _path(start, segments, steps=32):
    points = [start]
    for kind, *controls in segments:
        if kind == "L":
            points.append(controls[0])
        else:
            points.extend(_bezier([points[-1], *controls], steps))
    return points


class _Canvas:
    """Maps hero-SVG coordinates onto a square image drawn at twice the final size."""

    SUPERSAMPLE = 2

    def __init__(self, size):
        self.px = size * self.SUPERSAMPLE
        # The jar with its cloth spans y = 88..384 in SVG units: fit it into 70% of the height.
        self.k = self.px * 0.70 / (384 - 88)
        self.top = self.px * 0.135

    def pt(self, x, y):
        return (self.px / 2 + (x - 220) * self.k, self.top + (y - 88) * self.k)

    def pts(self, points):
        return [self.pt(x, y) for x, y in points]

    def box(self, x0, y0, x1, y1):
        return [*self.pt(x0, y0), *self.pt(x1, y1)]

    def s(self, length):
        """An SVG length in canvas pixels."""
        return length * self.k

    def layer(self):
        return Image.new("RGBA", (self.px, self.px), (0, 0, 0, 0))

    def mask(self):
        return Image.new("L", (self.px, self.px), 0)


def _soft(layer, canvas, radius):
    return layer.filter(ImageFilter.GaussianBlur(canvas.s(radius)))


def _clip(layer, mask):
    """Keep only the part of an RGBA layer that lies inside `mask`."""
    alpha = Image.new("L", layer.size, 0)
    alpha.paste(layer.getchannel("A"), mask=mask)
    clipped = layer.copy()
    clipped.putalpha(alpha)
    return clipped


def _background(c, colour):
    image = Image.new("RGBA", (c.px, c.px), (*CREAM, 255))
    draw = ImageDraw.Draw(image)
    # Pale pickles (garlic) get a slightly deeper circle so the jar still stands out.
    tint = _mix(colour, INK, 0.25) if _luminance(colour) > 0.72 else colour
    cx, cy = c.pt(220, 250)
    radius = c.px * 0.405
    draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=_mix(CREAM, tint, 0.2))
    ring, dot = radius * 1.075, c.s(1.9)
    for i in range(90):
        angle = 2 * math.pi * i / 90
        x, y = cx + ring * math.cos(angle), cy + ring * math.sin(angle)
        draw.ellipse([x - dot, y - dot, x + dot, y + dot], fill=_mix(CREAM, RING, 0.75))

    shadow = c.layer()
    ImageDraw.Draw(shadow).ellipse(c.box(104, 382, 336, 400), fill=(*_mix(INK, colour, 0.2), 95))
    return Image.alpha_composite(image, _soft(shadow, c, 6))


def _jar_body(c, colour, rng):
    """The pickle seen through the glass: pieces, seeds, an oil layer, shading and a highlight."""
    light, dark = _mix(colour, WHITE, 0.3), _mix(colour, INK, 0.3)
    body = Image.new("RGBA", (c.px, c.px), (*colour, 255))

    pieces = c.layer()
    draw = ImageDraw.Draw(pieces)
    for _ in range(110):
        x, y = c.pt(rng.uniform(112, 328), rng.uniform(170, 392))
        w, h = c.s(rng.uniform(9, 19)), c.s(rng.uniform(6, 12))
        shade = light if rng.random() < 0.6 else dark
        draw.ellipse([x - w, y - h, x + w, y + h], fill=(*shade, rng.randint(80, 140)))
    body = Image.alpha_composite(body, _soft(pieces, c, 1.6))

    seeds = c.layer()
    draw = ImageDraw.Draw(seeds)
    for _ in range(230):
        x, y = c.pt(rng.uniform(112, 328), rng.uniform(170, 392))
        r = c.s(rng.uniform(1.0, 1.9))
        speck = SEED if rng.random() < 0.75 else _mix(CLOTHS["red"][0], INK, 0.15)
        draw.ellipse([x - r, y - r, x + r, y + r], fill=(*speck, rng.randint(150, 220)))
    body = Image.alpha_composite(body, _soft(seeds, c, 0.25))

    oil = c.layer()
    wave = [(100, 150), (340, 150), (340, 196)]
    wave += [(x, 196 + (6 if i % 2 else 0)) for i, x in enumerate(range(320, 99, -20))]
    ImageDraw.Draw(oil).polygon(c.pts(wave), fill=(*_mix(colour, (110, 64, 8), 0.5), 115))
    body = Image.alpha_composite(body, _soft(oil, c, 2.5))

    shade = c.layer()
    draw = ImageDraw.Draw(shade)
    draw.ellipse(c.box(262, 150, 392, 430), fill=(*_mix(colour, INK, 0.65), 85))
    draw.ellipse(c.box(120, 350, 320, 420), fill=(*_mix(colour, INK, 0.6), 60))
    body = Image.alpha_composite(body, _soft(shade, c, 14))

    shine = c.layer()
    draw = ImageDraw.Draw(shine)
    curve = c.pts(_path((146, 236), [("C", (139, 272), (145, 318), (166, 352))], 24))
    draw.line(curve, fill=(255, 255, 255, 165), width=round(c.s(8)), joint="curve")
    draw.ellipse(c.box(150, 212, 160, 223), fill=(255, 255, 255, 150))
    return Image.alpha_composite(body, _soft(shine, c, 0.8))


def _spaced_text(draw, centre_x, baseline_y, text, font, fill, tracking):
    """Letter-spaced capitals (Pillow has no letter-spacing option), centred on centre_x."""
    widths = [draw.textlength(ch, font=font) for ch in text]
    x = centre_x - (sum(widths) + tracking * (len(text) - 1)) / 2
    for ch, width in zip(text, widths, strict=True):
        draw.text((x, baseline_y), ch, font=font, fill=fill, anchor="ls")
        x += width + tracking


def _dashed_rectangle(draw, box, dash, fill, width):
    x0, y0, x1, y1 = box
    for start, end, fixed, horizontal in (
        (x0, x1, y0, True),
        (x0, x1, y1, True),
        (y0, y1, x0, False),
        (y0, y1, x1, False),
    ):
        position = start
        while position < end:
            stop = min(position + dash, end)
            line = (
                [(position, fixed), (stop, fixed)]
                if horizontal
                else [(fixed, position), (fixed, stop)]
            )
            draw.line(line, fill=fill, width=width)
            position += dash * 2


def _label(c, image, text):
    draw = ImageDraw.Draw(image)
    x0, y0, x1, y1 = c.box(158, 236, 282, 330)
    border = _mix(LABEL, INK, 0.2)
    draw.rounded_rectangle([x0, y0, x1, y1], radius=c.s(12), fill=LABEL, outline=border, width=2)
    inset = c.s(6)
    _dashed_rectangle(
        draw, (x0 + inset, y0 + inset, x1 - inset, y1 - inset), c.s(3), _mix(LABEL, INK, 0.35), 2
    )
    centre = (x0 + x1) / 2
    small = _font(SANS_FONTS, round(c.s(8.5)))
    _spaced_text(draw, centre, y0 + c.s(24), "HOMEMADE", small, _mix(INK, LABEL, 0.25), c.s(2.2))
    size = round(c.s(27))
    name_font = _font(SERIF_FONTS, size)
    while size > 12 and draw.textlength(text, font=name_font) > (x1 - x0) - c.s(26):
        size -= 4
        name_font = _font(SERIF_FONTS, size)
    draw.text((centre, y0 + c.s(52)), text, font=name_font, fill=INK, anchor="ms")
    rule_y = y0 + c.s(62)
    draw.line(
        [(centre - c.s(16), rule_y), (centre + c.s(16), rule_y)],
        fill=LABEL_ACCENT,
        width=round(c.s(1.2)),
    )
    _spaced_text(draw, centre, y0 + c.s(80), "PICKLE", small, LABEL_ACCENT, c.s(2.4))


def _cloth(c, image, cloth_name):
    """The polka-dot cloth tied over the mouth of the jar, as in the hero illustration."""
    colour, shade, dot = CLOTHS[cloth_name]
    scallops = 9  # evenly spaced from x=294 to x=146, so the hem is symmetric
    width = (294 - 146) / scallops
    skirt = [(170, 139), (270, 139)]
    skirt += _path((270, 139), [("C", (278, 150), (290, 160), (294, 172))])[1:]
    for i in range(scallops):
        x = 294 - i * width
        skirt += _path((x, 172), [("Q", (x - width / 2, 182), (x - width, 172))], 10)[1:]
    skirt += _path((146, 172), [("C", (150, 160), (162, 150), (170, 139))])[1:]
    skirt, dome = c.pts(skirt), c.pts(_path(*CLOTH_DOME))

    cloth, cloth_mask = c.layer(), c.mask()
    draw = ImageDraw.Draw(cloth)
    draw.polygon(skirt, fill=(*shade, 255))
    draw.polygon(dome, fill=(*colour, 255))
    ImageDraw.Draw(cloth_mask).polygon(skirt, fill=255)
    ImageDraw.Draw(cloth_mask).polygon(dome, fill=255)
    for x, y, r in CLOTH_DOTS:
        draw.ellipse(c.box(x - r, y - r, x + r, y + r), fill=(*dot, 255))
    # Translucent fold lines go on their own layer and are blended in: drawing them straight
    # onto the cloth layer would replace its alpha and leave see-through stripes.
    folds = c.layer()
    fold_draw = ImageDraw.Draw(folds)
    for start, control, end in (
        ((204, 92), (196, 116), (206, 139)),
        ((238, 92), (246, 116), (236, 139)),
    ):
        fold_draw.line(
            c.pts(_path(start, [("Q", control, end)], 16)),
            fill=(*_mix(colour, INK, 0.45), 90),
            width=round(c.s(1.4)),
            joint="curve",
        )
    cloth = Image.alpha_composite(cloth, folds)
    image = Image.alpha_composite(image, _clip(cloth, cloth_mask))

    draw = ImageDraw.Draw(image)
    draw.line(
        c.pts(_path((168, 141), [("Q", (220, 151), (272, 141))], 24)),
        fill=STRING,
        width=round(c.s(5)),
        joint="curve",
    )
    draw.ellipse(c.box(250.5, 139.5, 261.5, 150.5), fill=STRING)
    for end in (((254, 149), (248, 164), (255, 179)), ((259, 149), (272, 160), (270, 177))):
        draw.line(
            c.pts(_path(end[0], [("Q", end[1], end[2])], 16)),
            fill=STRING,
            width=round(c.s(3.5)),
            joint="curve",
        )
    return image


def jar_image(label, colour, *, size=1200, seed=0, cloth="red"):
    """Return an RGB PIL image (size x size) of a pickle jar with `label` on it.

    `cloth` is a key of CLOTHS: "red" (default), "green" or "mustard".
    """
    rng = random.Random(seed)
    c = _Canvas(size)
    image = _background(c, colour)

    body_mask = c.mask()
    jar_outline = c.pts(_path(*JAR))
    ImageDraw.Draw(body_mask).polygon(jar_outline, fill=255)
    image = Image.alpha_composite(image, _clip(_jar_body(c, colour, rng), body_mask))
    ImageDraw.Draw(image).line(
        [*jar_outline, jar_outline[0]],
        fill=_mix(colour, INK, 0.5),
        width=round(c.s(1.6)),
        joint="curve",
    )

    _label(c, image, label)
    image = _cloth(c, image, cloth)

    draw = ImageDraw.Draw(image)
    for x in (126, 140, 152, 288, 300, 314):  # a few mustard seeds at the foot of the jar
        sx, sy = c.pt(x + rng.uniform(-3, 3), 397 + rng.uniform(-3, 3))
        r = c.s(2.3)
        draw.ellipse([sx - r, sy - r, sx + r, sy + r], fill=_mix(SEED, CREAM, 0.1))

    return image.convert("RGB").resize((size, size), Image.Resampling.LANCZOS)


def jar_png(label, colour, *, size=1200, seed=0, cloth="red"):
    """PNG bytes of jar_image(), ready to wrap in a Django ContentFile."""
    buffer = BytesIO()
    jar_image(label, colour, size=size, seed=seed, cloth=cloth).save(buffer, format="PNG")
    return buffer.getvalue()
