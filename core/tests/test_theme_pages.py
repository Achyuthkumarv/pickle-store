"""Every look-and-feel style, in light, dark and auto, renders the storefront's main pages, and
the stylesheet and templates keep to the design system's rules (PLAN2.md, Phase 11 guards)."""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.contrib.staticfiles import finders

from catalog.tests.factories import make_category, make_product
from core import theme
from core.models import SiteConfig
from orders.tests.factories import make_order

ROOT = Path(settings.BASE_DIR)
CSS = Path(finders.find("css/main.css")).read_text()


def tokens_layer_end(css):
    """Index just after the `@layer tokens { ... }` block."""
    start = css.index("@layer tokens {")
    depth = 0
    for index in range(start, len(css)):
        if css[index] == "{":
            depth += 1
        elif css[index] == "}":
            depth -= 1
            if depth == 0:
                return index + 1
    raise AssertionError("unclosed tokens layer")


# ---------- Every style renders every page ----------


@pytest.mark.parametrize("mode", ["light", "dark", "auto"])
@pytest.mark.parametrize("preset", list(theme.PRESETS))
def test_main_pages_render_in_every_style(client, django_user_model, preset, mode):
    config = SiteConfig.get()
    for field in theme.THEME_FIELDS:
        setattr(config, field, getattr(theme.PRESETS[preset], field))
    config.theme_preset = preset
    config.color_mode = mode
    config.save()
    product = make_product("Cold-pressed Sesame Oil")
    variant = product.variants.get()
    client.post("/cart/add/", {"variant_id": variant.pk, "quantity": 1})
    user = django_user_model.objects.create_user("asha@example.com", "pw")
    order = make_order([(variant, 1)], user=user)
    client.force_login(user)

    pages = [
        "/",
        "/shop/",
        product.get_absolute_url(),
        "/cart/",
        "/cart/drawer/",
        "/checkout/",
        "/account/",
        order.get_absolute_url(),
        "/no-such-page/",
    ]
    for url in pages:
        response = client.get(url)
        assert response.status_code == (404 if url == "/no-such-page/" else 200), url
        content = response.content.decode()
        if url != "/cart/drawer/":
            assert f'data-theme="{mode}"' in content, url
            assert f'data-fonts="{theme.PRESETS[preset].font_pairing}"' in content, url
            assert "<style>@layer tokens," in content, url


def test_checkout_and_payment_pages_have_no_tab_bar(client, db):
    product = make_product()
    client.post("/cart/add/", {"variant_id": product.variants.get().pk, "quantity": 1})

    assert '<nav class="tabbar"' in client.get("/").content.decode()
    assert '<nav class="tabbar"' not in client.get("/checkout/").content.decode()


def test_the_shop_menu_lists_active_categories(client, db):
    product = make_product()
    make_product("Hidden", category=make_category("Secret", is_active=False))

    content = client.get("/").content.decode()

    menu = content[content.index('<div class="submenu" id="shop-menu">') :]
    menu = menu[: menu.index("</div>")]
    assert f'href="/shop/category/{product.category.slug}/"' in menu
    assert "Secret" not in menu
    assert 'aria-controls="shop-menu" data-submenu-toggle>' in content


def test_logo_for_dark_backgrounds_follows_the_mode(client, db, tmp_path, settings):
    from catalog.tests.factories import image_upload

    settings.MEDIA_ROOT = tmp_path
    config = SiteConfig.get()
    config.logo = image_upload("logo.png", fmt="PNG")
    config.logo_dark = image_upload("logo-dark.png", fmt="PNG")
    config.color_mode = "auto"
    config.save()

    content = client.get("/").content.decode()

    assert '<source srcset="/media/site/logo-dark' in content
    assert 'media="(prefers-color-scheme: dark)"' in content


# ---------- Design-system guards ----------


def test_no_colour_values_outside_the_tokens_layer():
    rest = CSS[tokens_layer_end(CSS) :]
    # data: URIs carry the FSSAI veg / non-veg marks, whose colours the law fixes.
    rest = re.sub(r'url\("data:[^"]*"\)', "", rest)
    rest = re.sub(r"/\*.*?\*/", "", rest, flags=re.S)

    assert re.findall(r"#[0-9A-Fa-f]{3,8}\b", rest) == []
    assert re.findall(r"\brgba?\(\s*\d", rest) == []
    assert re.findall(r":\s*(?:white|black)\s*;", rest) == []


def test_every_custom_property_used_is_defined():
    built = theme.build(theme.DEFAULT_PRESET)
    defined = set(re.findall(r"(--[a-z0-9-]+)\s*:", CSS))
    defined |= set(built.light) | set(theme.static_tokens(built))
    used = set(re.findall(r"var\((--[a-z0-9-]+)\)", CSS))  # var(--x, fallback) is allowed

    assert used - defined == set()


def test_the_stylesheet_has_no_important_and_keeps_motion_in_its_layer():
    assert "!important" not in CSS
    motion = CSS[CSS.index("@layer motion {") : CSS.index("@layer utilities {")]
    outside = CSS.replace(motion, "")
    assert "@keyframes" not in outside
    assert '[data-motion="off"] { --dur-1: 0ms; --dur-2: 0ms; --dur-3: 0ms; }' in motion
    assert "@media (prefers-reduced-motion: reduce)" in motion
    # Fixed durations would ignore the motion setting.
    durations = re.findall(r"\b(\d*\.?\d+)m?s (?:ease|linear)", outside)
    assert [d for d in durations if float(d) != 0] == []


def template_files():
    return sorted((ROOT / "templates").rglob("*.html"))


def test_templates_have_no_colour_values_or_third_party_fonts():
    problems = []
    for path in template_files():
        text = path.read_text()
        for match in re.finditer(r"(?<![&\w])#[0-9A-Fa-f]{3,8}\b", text):
            before = text[max(0, match.start() - 6) : match.start()]
            if 'href="' in before or "id=" in before:
                continue  # a link to a part of the page, not a colour
            problems.append(f"{path.relative_to(ROOT)}: {match.group(0)}")
        if "fonts.googleapis.com" in text or "fonts.gstatic.com" in text:
            problems.append(f"{path.relative_to(ROOT)}: Google Fonts")
        if re.search(r"\bautoplay\b", text):
            problems.append(f"{path.relative_to(ROOT)}: autoplay")

    assert problems == []


def test_static_files_load_no_third_party_fonts():
    for path in (ROOT / "static").rglob("*"):
        if path.suffix in {".css", ".js", ".html"}:
            text = path.read_text()
            assert "fonts.googleapis.com" not in text and "fonts.gstatic.com" not in text, path


def test_motion_script_is_small_and_needs_no_hidden_markup():
    script = (ROOT / "static" / "js" / "motion.js").read_text()

    assert len(script.encode()) < 6 * 1024
    assert "no-js" not in script and "noscript" not in script
    # It never hides anything that is on screen: only what starts below the fold is marked.
    assert "getBoundingClientRect().top" in script


def test_html_element_carries_the_motion_level(client, db):
    config = SiteConfig.get()
    config.motion = "off"
    config.save()

    content = client.get("/").content.decode()

    assert 'data-motion="off"' in content
    assert "@view-transition" not in content


def test_emails_use_the_store_colours(db):
    from django.template.loader import render_to_string

    config = SiteConfig.get()
    config.color_primary = "#1F3A5F"
    config.font_pairing = "modern"
    config.save()
    order = make_order([(make_product().variants.get(), 2)])

    html = render_to_string(
        "emails/order_shipped.html",
        {
            "order": order,
            "items": list(order.items.all()),
            "site_config": config,
            "order_url": "https://example.com/o/",
            "site_url": "https://example.com/",
            "contact_url": "https://example.com/contact/",
            "whatsapp_link": "",
        },
    )

    built = theme.build(config)
    assert f"background:{built.light['--primary']};" in html
    assert "font-family:Arial,Helvetica,sans-serif" in html  # Space Grotesk headings: a sans
    assert "#3F6B2F" not in html


def test_page_without_a_theme_still_has_every_colour():
    """main.css's defaults are the Editorial light tokens, for pages rendered without the theme."""
    built = theme.build(
        SimpleNamespace(**{f: getattr(theme.DEFAULT_PRESET, f) for f in theme.THEME_FIELDS})
    )
    root = CSS[: tokens_layer_end(CSS)]

    for name, value in built.light.items():
        assert f"{name}: {value};" in root, name


def test_stylesheet_stays_within_its_download_budget():
    """main.css is served compressed; 30 KB gzip is the budget (Phase 11 outcome notes)."""
    import gzip

    assert len(gzip.compress(CSS.encode(), compresslevel=9)) < 30 * 1024
