"""The store's theme in the page <head>: {% theme_css %}, {% theme_preloads %}, {% theme_meta %}
and {% theme_attrs %} for the <html> element. See core/theme.py."""

from django import template
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe

from core import fonts
from core import theme as engine

register = template.Library()


def _config(context):
    return context.get("site_config")


@register.simple_tag(takes_context=True)
def theme_css(context):
    """The generated custom properties and @font-face rules, for an inline <style>. Every value
    is generated from validated settings and "</" is escaped, so it can't end the element."""
    config = _config(context)
    if config is None:
        return ""
    return mark_safe(engine.render_theme_css(config))  # noqa: S308 (generated, see above)


@register.simple_tag(takes_context=True)
def theme_preloads(context):
    """<link rel="preload"> for the two fonts every page uses (heading and text, latin)."""
    config = _config(context)
    if config is None:
        return ""
    settings = engine.Settings.from_config(config)
    return format_html_join(
        "\n  ",
        '<link rel="preload" href="{}" as="font" type="font/woff2" crossorigin>',
        ((url,) for url in fonts.preload_urls(settings.font_pairing)),
    )


@register.simple_tag(takes_context=True)
def theme_attrs(context):
    """data-theme, data-motion, data-radius and data-fonts for <html>."""
    config = _config(context)
    settings = engine.Settings.from_config(config)
    return format_html(
        'data-theme="{}" data-motion="{}" data-radius="{}" data-fonts="{}"',
        settings.color_mode,
        settings.motion,
        settings.radius,
        settings.font_pairing,
    )


@register.simple_tag(takes_context=True)
def theme_meta(context):
    """<meta name="theme-color">: the page colour, per colour scheme when the mode is auto."""
    config = _config(context)
    if config is None:
        return ""
    theme = engine.build(config)
    if theme.settings.color_mode == "auto":
        return format_html(
            '<meta name="theme-color" media="(prefers-color-scheme: light)" content="{}">\n  '
            '<meta name="theme-color" media="(prefers-color-scheme: dark)" content="{}">',
            theme.light["--paper"],
            theme.dark["--paper"],
        )
    tokens = theme.dark if theme.settings.color_mode == "dark" else theme.light
    return format_html('<meta name="theme-color" content="{}">', tokens["--paper"])


@register.simple_tag(takes_context=True)
def email_theme(context):
    """The store's colours for HTML emails ({% email_theme as t %} at the top of an email; its
    includes see `t` too). Always the light palette: mail apps darken emails themselves. Email
    clients don't load web fonts, so headings use Georgia for serif pairings, Arial otherwise."""
    config = context.get("site_config")
    theme = engine.build(config)
    tokens = theme.light
    serif = fonts.FAMILIES[theme.pairing.display].kind == "serif"
    return {
        "paper": tokens["--paper"],
        "card": tokens["--card"],
        "sunken": tokens["--sunken"],
        "ink": tokens["--ink"],
        "muted": tokens["--muted"],
        "border": engine.mix(tokens["--paper"], tokens["--ink"], 0.14),
        "primary": tokens["--primary"],
        "on_primary": tokens["--on-primary"],
        "primary_soft": tokens["--primary-soft-2"],
        "primary_text": tokens["--primary-text"],
        "accent_text": tokens["--accent-text"],
        "display_font": "Georgia,Times,serif" if serif else "Arial,Helvetica,sans-serif",
    }
