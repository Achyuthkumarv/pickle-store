import pytest

from core.models import SiteConfig

from .factories import make_category, make_image, make_product

pytestmark = pytest.mark.django_db


def test_home_shows_featured_active_products_only(client):
    featured = make_product("Mango Pickle", is_featured=True)
    make_image(featured, is_primary=True)
    make_product("Lemon Pickle")
    make_product("Retired Pickle", is_featured=True, is_active=False)
    make_product("Sold Out Pickle", is_featured=True, stock=0)

    response = client.get("/")

    assert [p.name for p in response.context["featured_products"]] == [
        "Sold Out Pickle",
        "Mango Pickle",
    ]
    content = response.content.decode()
    assert "Featured pickles" in content
    assert 'href="/shop/mango-pickle/"' in content
    assert "Lemon Pickle" not in content
    assert "Retired Pickle" not in content
    assert "₹199" in content


def test_home_shows_at_most_eight_featured_products(client):
    for number in range(10):
        make_product(f"Pickle {number}", is_featured=True)

    assert len(client.get("/").context["featured_products"]) == 8


def test_home_lists_active_categories(client):
    make_category("Veg pickles", description="Mango, lemon and more.")
    make_category("Festive specials", is_active=False)

    content = client.get("/").content.decode()

    assert 'href="/shop/category/veg-pickles/"' in content
    assert "Mango, lemon and more." in content
    assert "Festive specials" not in content


def test_home_sections_are_hidden_without_catalogue_data(client):
    content = client.get("/").content.decode()

    assert "Featured pickles" not in content
    assert "category-tiles" not in content


def test_home_shop_now_buttons_go_to_the_shop(client):
    content = client.get("/").content.decode()

    assert 'class="btn btn-primary btn-lg" href="/shop/">Shop Now' in content
    assert 'class="btn btn-accent btn-lg" href="/shop/">Shop Now' in content


def test_home_query_count(client, django_assert_max_num_queries):
    SiteConfig.get()
    for number in range(8):
        make_image(make_product(f"Pickle {number}", is_featured=True), is_primary=True)

    with django_assert_max_num_queries(8):
        client.get("/")


def test_category_tiles_show_the_whole_description_for_css_to_clamp(client):
    description = "Mango, lemon, gongura and more, made in small batches from seasonal produce."
    make_category("Veg pickles", description=description)

    content = client.get("/").content.decode()

    assert f'<span class="category-tile-desc">{description}</span>' in content
