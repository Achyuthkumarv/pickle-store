"""{{ cart_item_count }} for the header cart badge on every page.

The count is lazy: the context holds a function, and templates call callables when they use them
(https://docs.djangoproject.com/en/5.2/ref/templates/api/#variables-and-lookups). A page that never
shows the count costs no query, and a view that already knows it (the cart page) passes its own
cart_item_count, which takes priority over context processors in render():
https://docs.djangoproject.com/en/5.2/ref/templates/api/#using-requestcontext
Otherwise it is one aggregate query. It never creates a cart or a session.
"""

from functools import cache

from .services import cart_item_count


def cart_summary(request):
    @cache
    def count():
        return cart_item_count(request)

    return {"cart_item_count": count}
