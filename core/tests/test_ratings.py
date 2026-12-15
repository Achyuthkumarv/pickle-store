from decimal import Decimal

import pytest
from django.template import Context, Template

from core.templatetags.ratings import star_states


@pytest.mark.parametrize(
    ("rating", "expected"),
    [
        (5, ["full"] * 5),
        (4, ["full"] * 4 + ["empty"]),
        (Decimal("4.8"), ["full"] * 5),  # nearest half star is 5
        (Decimal("4.7"), ["full"] * 4 + ["half"]),
        (Decimal("4.3"), ["full"] * 4 + ["half"]),
        (Decimal("4.2"), ["full"] * 4 + ["empty"]),
        (Decimal("0.3"), ["half"] + ["empty"] * 4),
        (0, ["empty"] * 5),
        (7, ["full"] * 5),
        (None, ["empty"] * 5),
        ("", ["empty"] * 5),
    ],
)
def test_star_states(rating, expected):
    assert star_states(rating) == expected


def test_stars_include_keeps_the_exact_rating_in_the_label():
    html = Template('{% include "includes/_stars.html" with rating=rating %}').render(
        Context({"rating": Decimal("4.8")})
    )

    assert 'aria-label="Rated 4.8 out of 5"' in html
    assert html.count('class="star"') == 5


def test_whole_ratings_read_without_a_decimal():
    html = Template('{% include "includes/_stars.html" with rating=4 %}').render(Context())

    assert 'aria-label="Rated 4 out of 5"' in html
    assert html.count('class="star star-empty"') == 1
