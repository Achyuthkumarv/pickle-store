"""Build static/fonts/ from Google Fonts' source repository. Only needed to change the fonts.

    uv pip install -r requirements-dev.txt          # fonttools and brotli
    python manage.py fetch_fonts

For each family in core.fonts.FAMILIES it downloads the variable TTF (and italic, if any) from
github.com/google/fonts at a fixed commit, fixes the axes the site doesn't use, keeps weights
400-700, and writes two WOFF2 files per style: "latin" (with the rupee sign) and "latin-ext",
served with matching unicode-range so a browser only downloads the second for rarer letters.
Hinting is dropped (as Google Fonts does for most browsers); kerning, ligatures and tabular
figures stay. The family's OFL.txt is copied next to its files, as the licence requires.

It also measures each family against the local font that stands in while it loads (Arial for
sans, Times New Roman for serif) and records size-adjust and ascent/descent/line-gap overrides,
so text keeps its size and line breaks when the web font arrives:
https://developer.mozilla.org/en-US/docs/Web/CSS/@font-face/size-adjust
"""

import hashlib
import json
import logging
import tempfile
import urllib.parse
import urllib.request
from io import BytesIO
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from core.fonts import FAMILIES, FONTS_DIR, MANIFEST, SUBSETS

# github.com/google/fonts main on 2026-10-12. Change it to pick up font updates.
COMMIT = "66928797f271fed5ee428544e7229685e2d90127"
RAW = "https://raw.githubusercontent.com/google/fonts/{commit}/{path}"

# English letter frequencies (per cent) plus the space, for an average character width.
FREQUENCIES = {
    " ": 17.5, "a": 8.17, "b": 1.49, "c": 2.78, "d": 4.25, "e": 12.70, "f": 2.23, "g": 2.02,
    "h": 6.09, "i": 6.97, "j": 0.15, "k": 0.77, "l": 4.03, "m": 2.41, "n": 6.75, "o": 7.51,
    "p": 1.93, "q": 0.10, "r": 5.99, "s": 6.33, "t": 9.06, "u": 2.76, "v": 0.98, "w": 2.36,
    "x": 0.15, "y": 1.97, "z": 0.07,
}  # fmt: skip

# The stand-in fonts' average width in em, measured with FREQUENCIES on Liberation Sans and
# Liberation Serif Regular, which are metric-compatible with Arial and Times New Roman (same
# advance widths). Times New Roman is used for serifs: it is on Windows, macOS and iOS.
LOCAL_FALLBACKS = {
    "sans": {"local": ["Arial", "Liberation Sans", "Helvetica"], "avg_width": 0.4477},
    "serif": {"local": ["Times New Roman", "Liberation Serif", "Times"], "avg_width": 0.4057},
}

FEATURES = ["tnum", "lnum", "pnum", "onum", "case", "frac", "ss01"]


def unicodes(css_range):
    """'U+0000-00FF, U+0131' -> a set of code points."""
    points = set()
    for part in css_range.split(","):
        part = part.strip().removeprefix("U+")
        low, _, high = part.partition("-")
        points.update(range(int(low, 16), int(high or low, 16) + 1))
    return points


def average_width(font):
    """Weighted average advance width of FREQUENCIES' characters, in em."""
    cmap = font.getBestCmap()
    advances = font["hmtx"].metrics
    units = font["head"].unitsPerEm
    total = weight = 0.0
    for char, freq in FREQUENCIES.items():
        glyph = cmap.get(ord(char))
        if glyph:
            total += advances[glyph][0] * freq
            weight += freq
    return total / weight / units


class Command(BaseCommand):
    help = "Download, subset and measure the storefront fonts into static/fonts/."

    def add_arguments(self, parser):
        parser.add_argument("--commit", default=COMMIT, help="google/fonts commit to use.")
        parser.add_argument(
            "--only", nargs="*", default=None, help="Family keys to rebuild (default: all)."
        )

    def handle(self, *args, commit, only, **options):
        try:
            from fontTools import subset
            from fontTools.ttLib import TTFont
            from fontTools.varLib import instancer
        except ImportError as error:
            raise CommandError(
                "fetch_fonts needs fonttools and brotli: uv pip install -r requirements-dev.txt"
            ) from error

        self.subset, self.TTFont, self.instancer = subset, TTFont, instancer
        logging.getLogger("fontTools").setLevel(logging.WARNING)
        manifest = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}
        manifest["source"] = f"https://github.com/google/fonts/tree/{commit}"
        families = manifest.setdefault("families", {})
        keys = only or list(FAMILIES)
        for key in keys:
            if key not in FAMILIES:
                raise CommandError(f"Unknown family {key!r}. Choose from {', '.join(FAMILIES)}.")
        with tempfile.TemporaryDirectory() as tmp:
            for key in keys:
                families[key] = self.build(FAMILIES[key], commit, Path(tmp))
        manifest["families"] = {key: families[key] for key in FAMILIES if key in families}
        MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n")
        self.stdout.write(self.style.SUCCESS(f"Wrote {MANIFEST.relative_to(FONTS_DIR.parent)}"))

    def download(self, commit, path):
        url = RAW.format(commit=commit, path=urllib.parse.quote(path))
        with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 (fixed https URL)
            return url, response.read()

    def build(self, family, commit, tmp):
        out = FONTS_DIR / family.key
        out.mkdir(parents=True, exist_ok=True)
        for old in out.glob("*.woff2"):
            old.unlink()
        licence_path = family.source.rsplit("/", 1)[0] + "/OFL.txt"
        _, licence = self.download(commit, licence_path)
        (out / "OFL.txt").write_bytes(licence)

        info = {"name": family.name, "weights": list(family.weights), "files": [], "sources": []}
        styles = [("normal", family.source)]
        if family.italic_source:
            styles.append(("italic", family.italic_source))
        for style, path in styles:
            url, data = self.download(commit, path)
            info["sources"].append({"url": url, "sha256": hashlib.sha256(data).hexdigest()})
            font = self.limit_axes(family, self.TTFont(BytesIO(data)))
            if style == "normal":
                info["fallback"] = self.fallback(family, font)
            for subset_name, css_range in SUBSETS.items():
                name = f"{family.name.replace(' ', '')}-{style}.{subset_name}.woff2"
                size = self.write_subset(font, unicodes(css_range), out / name)
                info["files"].append(
                    {"file": name, "style": style, "subset": subset_name, "bytes": size}
                )
                self.stdout.write(f"  {family.key}/{name}: {size / 1024:.1f} KB")
        return info

    def limit_axes(self, family, font):
        axes = {axis.axisTag: axis for axis in font["fvar"].axes}
        limits = dict(family.pin)
        low, high = family.weights
        wght = axes["wght"]
        if wght.minValue > low or wght.maxValue < high:
            raise CommandError(f"{family.name} has weights {wght.minValue}-{wght.maxValue}.")
        # (min, default, max): 400 becomes the default instance, which the fallback is measured on.
        limits["wght"] = (low, 400, high)
        return self.instancer.instantiateVariableFont(font, limits, updateFontNames=False)

    def fallback(self, family, font):
        local = LOCAL_FALLBACKS[family.kind]
        units = font["head"].unitsPerEm
        hhea = font["hhea"]
        size_adjust = average_width(font) / local["avg_width"]
        return {
            "local": local["local"],
            "size_adjust": round(size_adjust * 100, 2),
            "ascent": round(hhea.ascent / units / size_adjust * 100, 2),
            "descent": round(abs(hhea.descent) / units / size_adjust * 100, 2),
            "line_gap": round(hhea.lineGap / units / size_adjust * 100, 2),
        }

    def write_subset(self, font, points, path):
        options = self.subset.Options()
        options.flavor = "woff2"
        options.layout_features = [*options.layout_features, *FEATURES]
        options.hinting = False
        options.name_IDs = [0, 1, 2, 3, 4, 5, 6, 13, 14]  # keep copyright and licence names
        options.notdef_outline = True
        copy = self.TTFont(BytesIO(self._bytes(font)))
        subsetter = self.subset.Subsetter(options=options)
        subsetter.populate(unicodes=points)
        subsetter.subset(copy)
        copy.flavor = "woff2"
        copy.save(path)
        return path.stat().st_size

    @staticmethod
    def _bytes(font):
        buffer = BytesIO()
        font.save(buffer)
        return buffer.getvalue()
