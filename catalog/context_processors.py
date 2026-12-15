"""{{ nav_categories }}: the active categories for the header's Shop menu, on every page.

Lazy like cart.context_processors: a page that never shows the menu runs no query, and the menu
runs one (pages are rendered once, so caching inside the request is enough).
"""

from functools import cache

from .models import Category


def nav_categories(request):
    @cache
    def categories():
        return list(Category.objects.filter(is_active=True).only("name", "slug"))

    return {"nav_categories": categories}
