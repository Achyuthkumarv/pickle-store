"""The four font pairings a store can choose, and the @font-face rules for the active one.

The WOFF2 files live in static/fonts/<family>/ and are made by `manage.py fetch_fonts`, which also
writes static/fonts/fonts.json: for each family its files, weight range and the metric overrides
that make the local fallback font take the same space while the web font loads (no layout jump).
All eight families are under the SIL Open Font License 1.1; each folder has its OFL.txt.
"""

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles.storage import staticfiles_storage

FONTS_DIR = Path(settings.BASE_DIR) / "static" / "fonts"
MANIFEST = FONTS_DIR / "fonts.json"

SERIF_STACK = 'Georgia, "Times New Roman", serif'
SANS_STACK = 'system-ui, -apple-system, "Segoe UI", Roboto, Arial, sans-serif'


@dataclass(frozen=True)
class Family:
    key: str  # folder name under static/fonts/
    name: str  # CSS font-family name
    source: str  # path of the variable TTF in github.com/google/fonts
    italic_source: str = ""
    kind: str = "sans"  # "serif" or "sans": which local font stands in while it loads
    # Variation axes fixed at one value (anything not listed keeps its full range), and the
    # weight range kept: a narrower range makes smaller files.
    pin: tuple = ()
    weights: tuple = (400, 700)

    @property
    def stack(self):
        return SERIF_STACK if self.kind == "serif" else SANS_STACK


FAMILIES = {
    family.key: family
    for family in [
        Family(
            "fraunces",
            "Fraunces",
            "ofl/fraunces/Fraunces[SOFT,WONK,opsz,wght].ttf",
            "ofl/fraunces/Fraunces-Italic[SOFT,WONK,opsz,wght].ttf",
            kind="serif",
            # Optical size stays variable: big headings get the display cut automatically.
            pin=(("SOFT", 0), ("WONK", 0)),
        ),
        Family("manrope", "Manrope", "ofl/manrope/Manrope[wght].ttf"),
        Family(
            "cormorant-garamond",
            "Cormorant Garamond",
            "ofl/cormorantgaramond/CormorantGaramond[wght].ttf",
            "ofl/cormorantgaramond/CormorantGaramond-Italic[wght].ttf",
            kind="serif",
        ),
        Family(
            "inter",
            "Inter",
            "ofl/inter/Inter[opsz,wght].ttf",
            "ofl/inter/Inter-Italic[opsz,wght].ttf",
            pin=(("opsz", 14),),
        ),
        Family("space-grotesk", "Space Grotesk", "ofl/spacegrotesk/SpaceGrotesk[wght].ttf"),
        Family(
            "inter-tight",
            "Inter Tight",
            "ofl/intertight/InterTight[wght].ttf",
            "ofl/intertight/InterTight-Italic[wght].ttf",
        ),
        Family(
            "lora",
            "Lora",
            "ofl/lora/Lora[wght].ttf",
            "ofl/lora/Lora-Italic[wght].ttf",
            kind="serif",
        ),
        Family(
            "nunito-sans",
            "Nunito Sans",
            "ofl/nunitosans/NunitoSans[YTLC,opsz,wdth,wght].ttf",
            "ofl/nunitosans/NunitoSans-Italic[YTLC,opsz,wdth,wght].ttf",
            pin=(("YTLC", 500), ("opsz", 12), ("wdth", 100)),
        ),
    ]
}


@dataclass(frozen=True)
class Pairing:
    key: str
    label: str
    display: str  # family key for headings
    body: str  # family key for text
    description: str


PAIRINGS = {
    pairing.key: pairing
    for pairing in [
        Pairing(
            "editorial",
            "Editorial",
            "fraunces",
            "manrope",
            "Fraunces headings with Manrope text: soft, characterful, modern.",
        ),
        Pairing(
            "classic",
            "Classic",
            "cormorant-garamond",
            "inter",
            "Cormorant Garamond headings with Inter text: refined, bookish, luxurious.",
        ),
        Pairing(
            "modern",
            "Modern",
            "space-grotesk",
            "inter-tight",
            "Space Grotesk headings with Inter Tight text: crisp, technical, confident.",
        ),
        Pairing(
            "warm",
            "Warm",
            "lora",
            "nunito-sans",
            "Lora headings with Nunito Sans text: friendly, homely, easy to read.",
        ),
    ]
}
PAIRING_CHOICES = [(p.key, p.label) for p in PAIRINGS.values()]
DEFAULT_PAIRING = "editorial"

# Google Fonts' "latin" range plus the rupee sign (U+20B9, normally in latin-ext), so a page
# of prices needs only the latin file. Ranges copied from fonts.googleapis.com/css2 responses.
LATIN = (
    "U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, "
    "U+0329, U+2000-206F, U+20AC, U+20B9, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD"
)
LATIN_EXT = (
    "U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+1D00-1DBF, U+1E00-1E9F, "
    "U+1EF2-1EFF, U+2020, U+20A0-20AB, U+20AD-20B8, U+20BA-20C4, U+2113, U+2C60-2C7F, "
    "U+A720-A7FF"
)
SUBSETS = {"latin": LATIN, "latin-ext": LATIN_EXT}


@cache
def manifest():
    """static/fonts/fonts.json as written by fetch_fonts ({} if the fonts were never fetched)."""
    try:
        return json.loads(MANIFEST.read_text())
    except FileNotFoundError:
        return {}


def pairing(key):
    return PAIRINGS.get(key) or PAIRINGS[DEFAULT_PAIRING]


def font_stack(family_key):
    """`"Fraunces", "Fraunces Fallback", Georgia, ...` for a CSS font-family value."""
    family = FAMILIES[family_key]
    return f'"{family.name}", "{family.name} Fallback", {family.stack}'


def _compact(css_range):
    return css_range.replace(", ", ",")


def _css_number(value):
    return f"{value:.2f}".rstrip("0").rstrip(".")


def face_rules(family_key):
    """@font-face rules for one family: its files, then the metric-matched local fallback."""
    family = FAMILIES[family_key]
    info = manifest().get("families", {}).get(family_key)
    if not info:
        return ""
    rules = []
    low, high = info["weights"]
    for face in info["files"]:
        url = staticfiles_storage.url(f"fonts/{family_key}/{face['file']}")
        rules.append(
            f'@font-face{{font-family:"{family.name}";font-style:{face["style"]};'
            f"font-weight:{low} {high};font-display:swap;"
            f'src:url("{url}") format("woff2");unicode-range:{_compact(SUBSETS[face["subset"]])}}}'
        )
    fallback = info["fallback"]
    sources = ", ".join(f'local("{name}")' for name in fallback["local"])
    rules.append(
        f'@font-face{{font-family:"{family.name} Fallback";src:{sources};'
        f"size-adjust:{_css_number(fallback['size_adjust'])}%;"
        f"ascent-override:{_css_number(fallback['ascent'])}%;"
        f"descent-override:{_css_number(fallback['descent'])}%;"
        f"line-gap-override:{_css_number(fallback['line_gap'])}%}}"
    )
    return "\n".join(rules)


def preload_urls(pairing_key):
    """The latin roman files of the active pairing: the only two fonts every page needs at once."""
    chosen = pairing(pairing_key)
    urls = []
    families = manifest().get("families", {})
    for family_key in dict.fromkeys([chosen.display, chosen.body]):
        for face in families.get(family_key, {}).get("files", []):
            if face["style"] == "normal" and face["subset"] == "latin":
                urls.append(staticfiles_storage.url(f"fonts/{family_key}/{face['file']}"))
    return urls
