"""The theme engine (core/theme.py), the fonts (core/fonts.py), the theme template tags, the
favicon and the look-and-feel settings."""

import re
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template import Context, Template

from core import fonts, theme
from core.models import SiteConfig
from core.validators import validate_favicon

AWKWARD = ["#ffff00", "#f5e6a0", "#ffc0cb", "#808080", "#0000ff", "#00ff00", "#111111", "#ffffff"]


def settings_for(**values):
    preset = theme.DEFAULT_PRESET
    base = {field: getattr(preset, field) for field in theme.THEME_FIELDS}
    return SimpleNamespace(**{**base, "theme_version": 1, **values})


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


# ---------- Colour maths ----------


@pytest.mark.parametrize(
    "colour", ["#3f6b2f", "#c98a2b", "#1f3a5f", "#e4572e", "#ffffff", "#000000"]
)
def test_oklch_round_trip(colour):
    assert theme.oklch_to_hex(*theme.hex_to_oklch(colour)) == colour


@pytest.mark.parametrize(
    "one, two, expected",
    [
        ("#000000", "#ffffff", 21.0),  # the WCAG maximum
        ("#777777", "#ffffff", 4.48),  # just fails 4.5:1 (WebAIM's classic example)
        ("#767676", "#ffffff", 4.54),  # the lightest grey that passes on white
        ("#ffffff", "#ffffff", 1.0),
    ],
)
def test_contrast_matches_wcag_examples(one, two, expected):
    assert theme.contrast(one, two) == pytest.approx(expected, abs=0.01)
    assert theme.contrast(two, one) == pytest.approx(expected, abs=0.01)


def test_scale_keeps_the_owners_colour_and_runs_light_to_dark():
    scale = theme.scale("#3F6B2F")

    assert list(scale) == list(theme.STEPS)
    assert scale[700] == "#3f6b2f"  # lightness 0.47: its nearest step
    lightness = [theme.hex_to_oklch(colour)[0] for colour in scale.values()]
    assert lightness == sorted(lightness, reverse=True)
    assert all(re.fullmatch(r"#[0-9a-f]{6}", colour) for colour in scale.values())


@pytest.mark.parametrize("colour", AWKWARD)
def test_every_colour_gives_a_valid_scale(colour):
    scale = theme.scale(colour)

    assert colour in scale.values()
    assert all(re.fullmatch(r"#[0-9a-f]{6}", value) for value in scale.values())


# ---------- Working colours ----------


def token_cases():
    for key, preset in theme.PRESETS.items():
        yield pytest.param(
            settings_for(**{f: getattr(preset, f) for f in theme.THEME_FIELDS}), id=key
        )
    for colour in AWKWARD:
        yield pytest.param(
            settings_for(color_primary=colour, color_accent=colour, color_neutral=colour),
            id=colour,
        )


@pytest.mark.parametrize("config", list(token_cases()))
@pytest.mark.parametrize("mode", ["light", "dark"])
def test_text_colours_are_readable_whatever_the_owner_picks(config, mode):
    tokens = getattr(theme.build(config), mode)

    for text, background in [
        ("--ink", "--paper"),
        ("--ink", "--card"),
        ("--muted", "--paper"),
        ("--muted", "--sunken"),
        ("--primary-text", "--paper"),
        ("--accent-text", "--paper"),
        ("--danger-text", "--danger-soft"),
        ("--success-text", "--success-soft"),
        ("--warning-text", "--warning-soft"),
    ]:
        assert theme.contrast(tokens[text], tokens[background]) >= 4.5, (text, background)
    for part, background in [("--field-border", "--card"), ("--focus", "--paper")]:
        assert theme.contrast(tokens[part], tokens[background]) >= 3, (part, background)
    # Bands are the primary colour in light mode: like buttons, a mid-tone that no text colour
    # reads on is the owner's call, reported as a warning rather than changed.
    band_ratio = theme.contrast(tokens["--on-band"], tokens["--band"])
    if mode == "dark":
        assert band_ratio >= 4.5
    elif band_ratio < 4.5:
        assert any("Text on buttons" in text for text in theme.contrast_warnings(config))


@pytest.mark.parametrize("key", list(theme.PRESETS))
def test_presets_have_readable_buttons_in_both_modes(key):
    built = theme.build(theme.PRESETS[key])

    for tokens in (built.light, built.dark):
        assert theme.contrast(tokens["--on-primary"], tokens["--primary"]) >= 4.5
        assert theme.contrast(tokens["--primary"], tokens["--paper"]) >= 3
    assert theme.contrast_warnings(theme.PRESETS[key]) == []


def test_dark_mode_is_a_mirror_of_light():
    built = theme.build(theme.DEFAULT_PRESET)

    assert theme.luminance(built.dark["--paper"]) < 0.02 < theme.luminance(built.light["--paper"])
    assert theme.luminance(built.dark["--ink"]) > 0.8 > theme.luminance(built.light["--ink"])
    assert "/ 0.14)" in built.dark["--hairline"] and "/ 0.11)" in built.light["--hairline"]


def test_a_pale_primary_is_deepened_and_the_owner_is_told():
    config = settings_for(color_primary="#F5E6A0")

    built = theme.build(config)
    notes = theme.contrast_notes(config)

    assert built.light["--primary"] != "#f5e6a0"
    assert theme.contrast(built.light["--primary"], built.light["--paper"]) >= 3
    assert any(
        level == "info" and "Primary on the light background" in text for level, text in notes
    )


def test_white_on_a_mid_yellow_button_is_a_warning():
    config = settings_for(color_primary="#C9A227", color_mode="light")

    warnings = theme.contrast_warnings(config)

    built = theme.build(config)
    if theme.contrast(built.light["--on-primary"], built.light["--primary"]) < 4.5:
        assert warnings and warnings[0].startswith("Text on buttons (light mode)")
    else:
        assert warnings == []


def test_bad_values_fall_back_to_the_default_style():
    config = settings_for(
        color_primary="red", color_accent="#12", font_pairing="comic", radius="", motion="spin"
    )

    settings = theme.Settings.from_config(config)

    assert settings.color_primary == theme.DEFAULT_PRESET.color_primary.lower()
    assert settings.color_accent == theme.DEFAULT_PRESET.color_accent.lower()
    assert settings.font_pairing == "editorial"
    assert settings.radius == "soft"
    assert settings.motion == "subtle"


# ---------- CSS output ----------


def test_css_has_every_token_inside_the_tokens_layer():
    css = theme.render_theme_css(settings_for())

    assert css.startswith("@layer tokens,base,layout,components,motion,utilities;")
    tokens_block = css[css.index("@layer tokens{") :]
    for name in theme.build(settings_for()).light:
        assert f"{name}:" in tokens_block
    for name in ("--radius", "--font-display", "--font-body", "--display-weight"):
        assert f"{name}:" in tokens_block
    assert "color-scheme:light" in css
    assert "prefers-color-scheme" not in css


def test_css_for_dark_and_auto():
    dark = theme.render_theme_css(settings_for(color_mode="dark", theme_version=2))
    auto = theme.render_theme_css(settings_for(color_mode="auto", theme_version=3))

    assert "color-scheme:dark" in dark and "prefers-color-scheme" not in dark
    assert "color-scheme:light" in auto
    assert "@media (prefers-color-scheme:dark){:root{color-scheme:dark;" in auto


def test_css_loads_only_the_chosen_fonts():
    css = theme.render_theme_css(settings_for(font_pairing="modern"))

    assert '@font-face{font-family:"Space Grotesk"' in css
    assert '@font-face{font-family:"Inter Tight"' in css
    assert "Fraunces" not in css
    assert '--font-display:"Space Grotesk", "Space Grotesk Fallback"' in css
    assert "size-adjust:" in css and "unicode-range:U+0000-00FF," in css


def test_view_transitions_follow_the_motion_setting():
    assert "@view-transition{navigation:auto}" in theme.render_theme_css(settings_for())
    css_off = theme.render_theme_css(settings_for(motion="off", theme_version=5))
    assert "@view-transition" not in css_off


def test_nothing_from_the_settings_can_end_the_style_element():
    css = theme.render_theme_css(
        settings_for(color_primary="</style><script>alert(1)</script>", font_pairing="</style>")
    )

    assert "</" not in css and "<script" not in css


def test_css_is_cached_per_set_of_settings(monkeypatch):
    calls = []
    real = theme._render
    monkeypatch.setattr(theme, "_render", lambda built: calls.append(1) or real(built))

    first = theme.render_theme_css(settings_for(theme_version=7))
    again = theme.render_theme_css(settings_for(theme_version=9))
    other = theme.render_theme_css(settings_for(color_primary="#1F3A5F"))

    assert again == first and len(calls) == 2
    assert other != first and "#1f3a5f" in other


@pytest.mark.django_db
def test_saving_the_settings_bumps_the_theme_version():
    config = SiteConfig.get()
    version = config.theme_version

    config.color_primary = "#1F3A5F"
    config.save()
    config.store_name = "Book Nook"
    config.save(update_fields=["store_name"])

    config.refresh_from_db()
    assert config.theme_version == version + 2


# ---------- Fonts ----------


@pytest.mark.parametrize("key", list(fonts.PAIRINGS))
def test_every_pairing_has_its_font_files_and_licence(key):
    pairing = fonts.PAIRINGS[key]
    families = fonts.manifest()["families"]

    for family_key in (pairing.display, pairing.body):
        info = families[family_key]
        folder = fonts.FONTS_DIR / family_key
        assert (folder / "OFL.txt").read_text().startswith("Copyright")
        subsets = {(face["style"], face["subset"]) for face in info["files"]}
        assert ("normal", "latin") in subsets and ("normal", "latin-ext") in subsets
        for face in info["files"]:
            path = folder / face["file"]
            assert path.read_bytes()[:4] == b"wOF2"
            assert path.stat().st_size == face["bytes"]
        assert 80 < info["fallback"]["size_adjust"] < 130


@pytest.mark.parametrize("key", list(fonts.PAIRINGS))
def test_preloads_are_the_two_latin_files_of_the_pairing(key):
    pairing = fonts.PAIRINGS[key]

    urls = fonts.preload_urls(key)

    assert len(urls) == 2
    for url, family_key in zip(urls, (pairing.display, pairing.body), strict=True):
        assert f"/fonts/{family_key}/" in url and "-normal.latin.woff2" in url


def test_the_latin_file_has_the_rupee_sign():
    from fontTools.ttLib import TTFont

    path = Path(fonts.FONTS_DIR / "manrope" / "Manrope-normal.latin.woff2")
    font = TTFont(BytesIO(path.read_bytes()))

    assert 0x20B9 in font.getBestCmap()
    assert "U+20B9" in fonts.LATIN and "U+20B9" not in fonts.LATIN_EXT


# ---------- Template tags and pages ----------


def render(source, **context):
    return Template("{% load theme %}" + source).render(Context(context))


def test_html_attributes_follow_the_settings():
    config = settings_for(color_mode="auto", motion="lively", radius="round", font_pairing="warm")

    attrs = render("{% theme_attrs %}", site_config=config)

    assert attrs == 'data-theme="auto" data-motion="lively" data-radius="round" data-fonts="warm"'


def test_theme_colour_meta_per_scheme_in_auto_mode():
    meta = render("{% theme_meta %}", site_config=settings_for(color_mode="auto"))

    assert meta.count('<meta name="theme-color"') == 2
    assert 'media="(prefers-color-scheme: dark)"' in meta


def test_preload_links_in_the_page(client, db):
    content = client.get("/").content.decode()

    for url in fonts.preload_urls("editorial"):
        assert (
            f'<link rel="preload" href="{url}" as="font" type="font/woff2" crossorigin>' in content
        )
    assert "fonts.googleapis.com" not in content
    assert "<style>@layer tokens," in content


@pytest.mark.django_db
def test_favicon_is_the_first_letter_on_the_primary_colour(client):
    config = SiteConfig.get()
    config.store_name = "<b>ook Nook"
    config.save()

    response = client.get("/favicon.svg")

    svg = response.content.decode()
    assert response["Content-Type"] == "image/svg+xml"
    assert 'fill="#3f6b2f"' in svg
    assert ">&lt;</text>" in svg
    assert "max-age=86400" in response["Cache-Control"]


@pytest.mark.django_db
def test_an_uploaded_favicon_replaces_the_generated_one(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    config = SiteConfig.get()
    config.favicon = SimpleUploadedFile("icon.png", b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    config.save()

    content = client.get("/").content.decode()

    assert '<link rel="icon" href="/media/site/icon' in content
    assert "/favicon.svg?v=" not in content


# ---------- Favicon uploads ----------


def upload(name, content):
    return SimpleUploadedFile(name, content)


@pytest.mark.parametrize(
    "content",
    [
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><a href="javascript:alert(1)"><rect/></a></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><image href="https://evil.example/x.png"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><p>hi</p></foreignObject></svg>',
        b'<!DOCTYPE svg [<!ENTITY a "aaaa">]><svg xmlns="http://www.w3.org/2000/svg">&a;</svg>',
        b"<html><body>not an svg</body></html>",
        b"not xml at all",
    ],
)
def test_unsafe_or_broken_svg_favicons_are_refused(content):
    with pytest.raises(ValidationError):
        validate_favicon(upload("icon.svg", content))


def test_plain_svg_and_png_favicons_are_accepted():
    validate_favicon(
        upload(
            "icon.svg",
            b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8">'
            b'<defs><path id="p" d="M0 0h8"/></defs><use href="#p"/>'
            b'<rect width="8" height="8" fill="#123456"/></svg>',
        )
    )
    validate_favicon(upload("icon.png", b"\x89PNG\r\n\x1a\n" + b"0" * 32))


def test_large_or_fake_png_favicons_are_refused():
    with pytest.raises(ValidationError, match="100 KB"):
        validate_favicon(upload("icon.png", b"\x89PNG\r\n\x1a\n" + b"0" * 110_000))
    with pytest.raises(ValidationError, match="not a PNG"):
        validate_favicon(upload("icon.png", b"GIF89a"))
