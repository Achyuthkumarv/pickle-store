"""The theme engine: turns the store's look-and-feel settings into CSS custom properties.

The owner picks three colours (primary, accent and a neutral tint), a font pairing, a corner
radius, light/dark/auto and a motion level. This module expands each colour into a 10-step
scale (50 lightest ... 900 darkest) in OKLCH, so steps look evenly spaced to the eye, and derives
the page's working colours from them: surfaces, text, borders, the focus ring and the
success/warning/danger colours. Text colours are nudged until they meet WCAG contrast, so a pale
brand colour still gives readable links; contrast_warnings() reports what can't be fixed
silently (for example white text on a light button).

The maths runs here, in Python, and the browser receives plain hex values, so the theme works in
browsers without oklch() support. OKLab: https://bottosson.github.io/posts/oklab/ ; contrast:
https://www.w3.org/TR/WCAG22/#dfn-contrast-ratio
"""

import hashlib
import math
import re
from dataclasses import dataclass

from django.contrib.staticfiles.storage import staticfiles_storage
from django.core.cache import cache

from . import fonts

HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
STEPS = (50, 100, 200, 300, 400, 500, 600, 700, 800, 900)
# Lightness of each step for a colour that sits at its natural place, and how much of the base
# colour's chroma each step keeps (pale tints and deep shades are less saturated).
LIGHTNESS = dict(
    zip(STEPS, (0.975, 0.94, 0.88, 0.80, 0.71, 0.62, 0.53, 0.45, 0.37, 0.29), strict=True)
)
CHROMA = dict(zip(STEPS, (0.12, 0.25, 0.45, 0.65, 0.85, 1.0, 1.0, 0.92, 0.82, 0.70), strict=True))
NEUTRAL_LIGHTNESS = dict(
    zip(STEPS, (0.975, 0.95, 0.90, 0.83, 0.72, 0.60, 0.50, 0.41, 0.30, 0.21), strict=True)
)

TEXT_CONTRAST = 4.5  # WCAG 1.4.3, normal text
UI_CONTRAST = 3.0  # WCAG 1.4.11, buttons, borders, focus rings; and large text

RADII = {
    # (small, default, large)
    "sharp": (2, 2, 4),
    "soft": (6, 10, 16),
    "round": (12, 20, 28),
}
RADIUS_CHOICES = [("sharp", "Sharp"), ("soft", "Soft"), ("round", "Round")]
COLOR_MODE_CHOICES = [
    ("light", "Light"),
    ("dark", "Dark"),
    ("auto", "Follow the visitor's device"),
]
MOTION_CHOICES = [
    ("off", "Off: no movement"),
    ("subtle", "Subtle: confirm actions only"),
    ("lively", "Lively: also reveal sections on scroll"),
]

# Per pairing: heading weight, letter spacing and a size factor (Cormorant's small x-height needs
# bigger headings to look the same size).
DISPLAY_TUNING = {
    "editorial": ("600", "-0.02em", "1"),
    "classic": ("600", "-0.01em", "1.12"),
    "modern": ("600", "-0.03em", "0.96"),
    "warm": ("700", "-0.01em", "1"),
}


@dataclass(frozen=True)
class Preset:
    key: str
    label: str
    color_primary: str
    color_accent: str
    color_neutral: str
    font_pairing: str
    radius: str
    color_mode: str
    motion: str


PRESETS = {
    preset.key: preset
    for preset in [
        Preset(
            "editorial", "Editorial", "#3F6B2F", "#C98A2B", "#8C8679", "editorial", "soft",
            "light", "subtle",
        ),
        Preset(
            "classic", "Classic", "#1F3A5F", "#B08D57", "#8A8577", "classic", "sharp", "light",
            "subtle",
        ),
        Preset(
            "modern", "Modern", "#22262E", "#E4572E", "#7D8590", "modern", "soft", "light",
            "lively",
        ),
        Preset(
            "warm", "Warm", "#3F6B2F", "#E5B84B", "#A39A88", "warm", "round", "light", "subtle",
        ),
    ]
}  # fmt: skip
PRESET_CHOICES = [(p.key, p.label) for p in PRESETS.values()]
DEFAULT_PRESET = PRESETS["editorial"]
THEME_FIELDS = (
    "color_primary",
    "color_accent",
    "color_neutral",
    "font_pairing",
    "radius",
    "color_mode",
    "motion",
)

# Fixed hues for success, warning, danger and info; their lightness and chroma come from the same
# scale as the brand colours.
SEMANTIC = {
    "success": "#2E7D4F",
    "warning": "#B7791F",
    "danger": "#B83A2C",
    "info": "#2F5F8A",
}
WHATSAPP_GREEN = "#128C4A"  # WhatsApp's own brand colour, the same in every theme


# ---------- Colour maths ----------


def hex_to_rgb(value):
    value = value.lstrip("#")
    return tuple(int(value[i : i + 2], 16) / 255 for i in (0, 2, 4))


def rgb_to_hex(rgb):
    return "#" + "".join(f"{round(min(max(c, 0.0), 1.0) * 255):02x}" for c in rgb)


def _to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _from_linear(c):
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def _linear_to_oklab(r, g, b):
    lms = (
        0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b,
        0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b,
        0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b,
    )
    l_, m_, s_ = (math.copysign(abs(v) ** (1 / 3), v) for v in lms)
    return (
        0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
        1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
        0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_,
    )


def _oklab_to_linear(L, a, b):
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b
    lc, mc, sc = l_**3, m_**3, s_**3
    return (
        4.0767416621 * lc - 3.3077115913 * mc + 0.2309699292 * sc,
        -1.2684380046 * lc + 2.6097574011 * mc - 0.3413193965 * sc,
        -0.0041960863 * lc - 0.7034186147 * mc + 1.7076147010 * sc,
    )


def hex_to_oklch(value):
    """'#3f6b2f' -> (L 0..1, C, H degrees)."""
    L, a, b = _linear_to_oklab(*(_to_linear(c) for c in hex_to_rgb(value)))
    return L, math.hypot(a, b), math.degrees(math.atan2(b, a)) % 360


def oklch_to_hex(L, C, H):
    """OKLCH -> hex, lowering the chroma (keeping lightness and hue) until it fits in sRGB."""
    L = min(max(L, 0.0), 1.0)

    def linear(chroma):
        h = math.radians(H)
        return _oklab_to_linear(L, chroma * math.cos(h), chroma * math.sin(h))

    def fits(rgb):
        return all(-1e-4 <= c <= 1 + 1e-4 for c in rgb)

    rgb = linear(C)
    if not fits(rgb):
        low, high = 0.0, C
        for _ in range(24):
            mid = (low + high) / 2
            if fits(linear(mid)):
                low = mid
            else:
                high = mid
        rgb = linear(low)
    return rgb_to_hex(tuple(_from_linear(min(max(c, 0.0), 1.0)) for c in rgb))


def luminance(value):
    """WCAG relative luminance of a hex colour."""
    r, g, b = (_to_linear(c) for c in hex_to_rgb(value))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(one, two):
    """WCAG contrast ratio between two hex colours, 1 to 21."""
    a, b = sorted((luminance(one), luminance(two)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def mix(one, two, amount):
    """`amount` (0..1) of `two` mixed into `one`, in OKLab (like CSS color-mix in oklab)."""
    a = _linear_to_oklab(*(_to_linear(c) for c in hex_to_rgb(one)))
    b = _linear_to_oklab(*(_to_linear(c) for c in hex_to_rgb(two)))
    lab = [x + (y - x) * amount for x, y in zip(a, b, strict=True)]
    return rgb_to_hex(tuple(_from_linear(min(max(c, 0.0), 1.0)) for c in _oklab_to_linear(*lab)))


def rgb_triplet(value):
    """'#23211e' -> '35 33 30', for rgb(var(--x-rgb) / 0.2) in CSS."""
    return " ".join(str(round(c * 255)) for c in hex_to_rgb(value))


# ---------- Scales ----------


def nearest_step(lightness):
    return min(STEPS, key=lambda step: abs(LIGHTNESS[step] - lightness))


def scale(value):
    """A 10-step scale around `value`. The step nearest the colour's own lightness is the colour
    itself, exactly; the steps either side spread evenly towards near-white and near-black."""
    L, C, H = hex_to_oklch(value)
    anchor = nearest_step(L)
    top, bottom = LIGHTNESS[50], LIGHTNESS[900]
    result = {}
    for step in STEPS:
        if step == anchor:
            result[step] = value.lower()
            continue
        if step < anchor:  # lighter: share the gap between L and the top proportionally
            span = LIGHTNESS[50] - LIGHTNESS[anchor]
            t = (LIGHTNESS[step] - LIGHTNESS[anchor]) / span if span else 0
            lightness = L + (max(top, L) - L) * t
        else:
            span = LIGHTNESS[anchor] - LIGHTNESS[900]
            t = (LIGHTNESS[anchor] - LIGHTNESS[step]) / span if span else 0
            lightness = L - (L - min(bottom, L)) * t
        chroma = C * CHROMA[step] / CHROMA[anchor]
        result[step] = oklch_to_hex(lightness, chroma, H)
    return result


def neutral_scale(value):
    """Greys tinted with the neutral colour's hue; at most a whisper of its chroma."""
    _, C, H = hex_to_oklch(value)
    chroma = min(C, 0.03)
    return {
        step: oklch_to_hex(NEUTRAL_LIGHTNESS[step], chroma * (0.4 + 0.6 * step / 900), H)
        for step in STEPS
    }


def _passing(candidates, background, ratio):
    """The first candidate with at least `ratio` contrast on `background`, else the best one."""
    for candidate in candidates:
        if contrast(candidate, background) >= ratio:
            return candidate
    return max(candidates, key=lambda c: contrast(c, background))


def _text_on(fill, light, dark):
    """White-ish or ink-ish text for a filled surface: white when it reads, else whichever
    reads better."""
    if contrast(light, fill) >= TEXT_CONTRAST:
        return light
    return max((light, dark), key=lambda c: contrast(c, fill))


# ---------- Tokens ----------


def clean_hex(value, default):
    return value.lower() if isinstance(value, str) and HEX.match(value) else default.lower()


@dataclass
class Settings:
    """The theme fields, validated: anything unexpected falls back to the default preset, so a
    bad value can never reach the CSS."""

    color_primary: str
    color_accent: str
    color_neutral: str
    font_pairing: str
    radius: str
    color_mode: str
    motion: str

    @classmethod
    def from_config(cls, config):
        default = DEFAULT_PRESET

        def choice(name, allowed):
            value = getattr(config, name, "")
            return value if value in allowed else getattr(default, name)

        return cls(
            color_primary=clean_hex(getattr(config, "color_primary", ""), default.color_primary),
            color_accent=clean_hex(getattr(config, "color_accent", ""), default.color_accent),
            color_neutral=clean_hex(getattr(config, "color_neutral", ""), default.color_neutral),
            font_pairing=choice("font_pairing", fonts.PAIRINGS),
            radius=choice("radius", RADII),
            color_mode=choice("color_mode", dict(COLOR_MODE_CHOICES)),
            motion=choice("motion", dict(MOTION_CHOICES)),
        )


def semantic_tokens(settings, primary, accent, neutral, dark=False):
    """The working colours for one mode, from the three scales."""
    n = neutral
    if dark:
        paper = oklch_to_hex(
            0.18, min(hex_to_oklch(n[500])[1], 0.02) * 0.85, hex_to_oklch(n[500])[2]
        )
        card = mix(paper, n[50], 0.05)
        raised = mix(paper, n[50], 0.09)
        sunken = mix(paper, "#000000", 0.25)
        ink = n[50]
        ink_2 = n[200]
        light_text, dark_text = n[50], paper
    else:
        paper = n[50]
        card = mix(n[50], "#ffffff", 0.7)
        raised = mix(n[50], "#ffffff", 0.85)
        sunken = n[100]
        ink = n[900]
        ink_2 = n[800]
        light_text, dark_text = "#ffffff", n[900]

    def brand(colours, base):
        """(fill, hover fill, text on fill, soft tint, stronger tint, text colour on paper)."""
        base_step = _base_step(colours, base)
        if dark:
            # Light steps on the dark page, chroma reduced 15%: the first that stands out from the
            # page (3:1) and carries readable text (4.5:1).
            candidates = [_desaturate(colours[s], 0.85) for s in (400, 300, 200, 100)]
            fill = next(
                (
                    c
                    for c in candidates
                    if contrast(c, paper) >= UI_CONTRAST
                    and contrast(_text_on(c, light_text, dark_text), c) >= TEXT_CONTRAST
                ),
                candidates[-1],
            )
            hover = mix(fill, "#ffffff", 0.14)
            soft = mix(paper, colours[500], 0.16)
            soft_2 = mix(paper, colours[500], 0.26)
            text = _passing([colours[s] for s in (300, 200, 100, 50)], card, TEXT_CONTRAST)
        else:
            fill = colours[base_step]
            if contrast(fill, paper) < UI_CONTRAST:
                fill = _passing([colours[s] for s in STEPS if s >= base_step], paper, UI_CONTRAST)
            hover = mix(fill, ink, 0.18)
            soft = colours[50]
            soft_2 = colours[100]
            text = _passing(
                [colours[s] for s in STEPS if s >= base_step] + [ink], sunken, TEXT_CONTRAST
            )
        on = _text_on(fill, light_text, dark_text)
        return fill, hover, on, soft, soft_2, text

    tokens = {}
    for name, colours, base in (
        ("primary", primary, settings.color_primary),
        ("accent", accent, settings.color_accent),
    ):
        fill, hover, on, soft, soft_2, text = brand(colours, base)
        tokens.update(
            {
                f"--{name}": fill,
                f"--{name}-hover": hover,
                f"--on-{name}": on,
                f"--{name}-soft": soft,
                f"--{name}-soft-2": soft_2,
                f"--{name}-text": text,
            }
        )
    for name, value in SEMANTIC.items():
        fill, hover, on, soft, soft_2, text = brand(scale(value), value)
        tokens.update(
            {
                f"--{name}": fill,
                f"--{name}-hover": hover,
                f"--on-{name}": on,
                f"--{name}-soft": soft,
                f"--{name}-text": _passing([text, ink], soft, TEXT_CONTRAST),
            }
        )

    # Large brand-coloured bands (call-to-action, story panel): the primary fill in light mode; in
    # dark mode the primary's deepest shade, so a band never becomes a big light block.
    if dark:
        band = _passing(
            [_desaturate(primary[s], 0.85) for s in (900, 800)] + [sunken], ink, TEXT_CONTRAST
        )
        on_band = ink
    else:
        band, on_band = tokens["--primary"], tokens["--on-primary"]
    tokens.update({"--band": band, "--on-band": on_band})

    muted = _passing(
        [n[s] for s in ((400, 300, 200, 100) if dark else (500, 600, 700, 800))] + [ink],
        sunken,
        TEXT_CONTRAST,
    )
    field_border = _passing(
        [n[s] for s in ((500, 400, 300) if dark else (400, 500, 600))] + [ink], card, UI_CONTRAST
    )
    focus = _passing([tokens["--accent-text"], tokens["--primary-text"], ink], paper, UI_CONTRAST)
    star = _passing(
        [accent[s] for s in ((400, 300, 200) if dark else (500, 600, 700))]
        + [tokens["--accent-text"]],
        card,
        UI_CONTRAST,
    )
    tokens.update(
        {
            "--paper": paper,
            "--card": card,
            "--raised": raised,
            "--sunken": sunken,
            "--ink": ink,
            "--ink-2": ink_2,
            "--muted": muted,
            "--ink-rgb": rgb_triplet(ink),
            "--paper-rgb": rgb_triplet(paper),
            "--shadow-rgb": rgb_triplet(n[900] if not dark else "#000000"),
            "--hairline": f"rgb({rgb_triplet(ink)} / {0.14 if dark else 0.11})",
            "--hairline-strong": f"rgb({rgb_triplet(ink)} / {0.22 if dark else 0.18})",
            "--field-border": field_border,
            "--focus": focus,
            "--star": star,
            "--scrim": f"rgb({rgb_triplet(sunken if dark else n[900])} / {0.7 if dark else 0.42})",
            "--whatsapp": WHATSAPP_GREEN,
        }
    )
    return tokens


def _base_step(colours, base):
    """The step that holds the owner's colour exactly (scale() puts it at its nearest step)."""
    for step in STEPS:
        if colours[step] == base.lower():
            return step
    return nearest_step(hex_to_oklch(base)[0])


def _desaturate(value, factor):
    L, C, H = hex_to_oklch(value)
    return oklch_to_hex(L, C * factor, H)


@dataclass
class Theme:
    settings: Settings
    primary: dict
    accent: dict
    neutral: dict
    light: dict
    dark: dict

    @property
    def pairing(self):
        return fonts.pairing(self.settings.font_pairing)


def build(config):
    settings = Settings.from_config(config)
    primary = scale(settings.color_primary)
    accent = scale(settings.color_accent)
    neutral = neutral_scale(settings.color_neutral)
    return Theme(
        settings=settings,
        primary=primary,
        accent=accent,
        neutral=neutral,
        light=semantic_tokens(settings, primary, accent, neutral),
        dark=semantic_tokens(settings, primary, accent, neutral, dark=True),
    )


def contrast_notes(config):
    """What the owner should know about the chosen colours, as (level, message) pairs.

    "warning": something the engine can't fix (text on a primary button below 4.5:1).
    "info": a colour the engine adjusted (a pale accent drawn a shade darker so it stands out).
    The accent fill never carries text in the storefront, so only its visibility matters.
    """
    theme = build(config)
    mode = theme.settings.color_mode
    notes = []
    modes = [("light", theme.light), ("dark", theme.dark)]
    for name, tokens in modes:
        if mode != "auto" and mode != name:
            continue
        ratio = contrast(tokens["--on-primary"], tokens["--primary"])
        if ratio < TEXT_CONTRAST:
            notes.append(
                (
                    "warning",
                    f"Text on buttons ({name} mode) is {ratio:.1f}:1, which may be hard to read. "
                    f"Aim for {TEXT_CONTRAST:g}:1: choose a darker or a lighter primary colour.",
                )
            )
    if mode != "dark":
        paper = theme.light["--paper"]
        for field, token, label in (
            ("color_primary", "--primary", "Primary"),
            ("color_accent", "--accent", "Accent"),
        ):
            chosen = getattr(theme.settings, field)
            ratio = contrast(chosen, paper)
            if ratio < UI_CONTRAST:
                notes.append(
                    (
                        "info",
                        f"{label} on the light background is {ratio:.1f}:1, below the "
                        f"{UI_CONTRAST:g}:1 that buttons and highlights need, so the site uses "
                        f"a deeper shade ({theme.light[token]}) for them.",
                    )
                )
    return notes


def contrast_warnings(config):
    """Only the problems the engine could not fix (for the admin's warning box)."""
    return [message for level, message in contrast_notes(config) if level == "warning"]


# ---------- CSS ----------


def _declarations(tokens):
    return ";".join(f"{name}:{value}" for name, value in tokens.items())


def static_tokens(theme):
    """Tokens that don't change with light/dark: radius and fonts. (The 10-step scales stay in
    Python: components use the derived tokens, and the admin shows the scales as swatches.)"""
    small, default, large = RADII[theme.settings.radius]
    pairing = theme.pairing
    weight, tracking, size = DISPLAY_TUNING[pairing.key]
    tokens = {}
    tokens.update(
        {
            "--radius-sm": f"{small}px",
            "--radius": f"{default}px",
            "--radius-lg": f"{large}px",
            "--font-display": fonts.font_stack(pairing.display),
            "--font-body": fonts.font_stack(pairing.body),
            "--display-weight": weight,
            "--display-tracking": tracking,
            "--display-size": size,
        }
    )
    return tokens


def render_theme_css(config):
    """The <style> contents for the store's theme, cached under a digest of the settings and the
    static files' version (a deploy with new font files changes their URLs). The digest, not
    theme_version, is the key: two stores sharing one cache can't get each other's CSS."""
    settings = Settings.from_config(config)
    fingerprint = f"{settings!r}|{staticfiles_storage.url('css/main.css')}"
    key = "theme-css:" + hashlib.sha256(fingerprint.encode()).hexdigest()[:32]
    css = cache.get(key)
    if css is None:
        css = _render(build(config))
        cache.set(key, css, 60 * 60 * 24)
    return css


def _render(theme):
    mode = theme.settings.color_mode
    light = {"color-scheme": "light", **theme.light}
    dark = {"color-scheme": "dark", **theme.dark}
    root = {**static_tokens(theme), **(dark if mode == "dark" else light)}
    parts = [
        "@layer tokens,base,layout,components,motion,utilities;",
        "\n".join(filter(None, (fonts.face_rules(k) for k in dict.fromkeys(_families(theme))))),
        f"@layer tokens{{:root{{{_declarations(root)}}}",
    ]
    if mode == "auto":
        parts.append(f"@media (prefers-color-scheme:dark){{:root{{{_declarations(dark)}}}}}")
    parts.append("}")
    if theme.settings.motion != "off":
        # Cross-fade between pages where supported: https://developer.chrome.com/docs/web-platform/view-transitions/cross-document
        parts.append(
            "@media (prefers-reduced-motion:no-preference){@view-transition{navigation:auto}}"
        )
    css = "\n".join(p for p in parts if p)
    # Belt and braces: every value above is generated, but nothing may close the <style>.
    return css.replace("</", "<\\/")


def _families(theme):
    pairing = theme.pairing
    return [pairing.display, pairing.body]


def theme_color(config):
    """For <meta name="theme-color">: the page background, so the phone's browser bar matches."""
    theme = build(config)
    return theme.dark["--paper"] if theme.settings.color_mode == "dark" else theme.light["--paper"]
