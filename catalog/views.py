"""Shop listing (with category pages), and product pages.

Generic views: https://docs.djangoproject.com/en/5.2/ref/class-based-views/
Pagination: https://docs.djangoproject.com/en/5.2/ref/paginator/
Every filter is a GET parameter, so any filtered view has a shareable URL.
"""

from dataclasses import dataclass

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import urlencode
from django.views.generic import DetailView, ListView

from core.utils import over_limit

from . import seo
from .forms import ALREADY_REVIEWED, ReviewForm
from .models import Category, Product

DEFAULT_SORT = "newest"
SORT_OPTIONS = {
    "newest": ("Newest", ("-created_at", "-pk")),
    "price_asc": ("Price: low to high", ("min_price", "name")),
    "price_desc": ("Price: high to low", ("-min_price", "name")),
    "rating": ("Top rated", (F("avg_rating").desc(nulls_last=True), "-review_count", "name")),
}
VEG_OPTIONS = {"1": "Veg only", "0": "Non-veg only"}
MAX_SEARCH_LENGTH = 100
# Control characters in GET parameters: tabs and line breaks become spaces, the rest (NUL, which
# PostgreSQL rejects in text, included) are removed. Used with str.translate().
CONTROL_CHARACTERS = {
    **{code: None for code in [*range(0x20), *range(0x7F, 0xA0)]},
    **{code: " " for code in (0x09, 0x0A, 0x0B, 0x0C, 0x0D)},
}


def clean_param(params, name):
    """A GET parameter as plain text: control characters removed, whitespace collapsed."""
    return " ".join(params.get(name, "").translate(CONTROL_CHARACTERS).split())


def shop_url(category=None, **params):
    """/shop/ (or a category page) plus the given non-empty GET parameters."""
    path = category.get_absolute_url() if category else reverse("catalog:shop")
    query = urlencode({key: value for key, value in params.items() if value})
    return f"{path}?{query}" if query else path


@dataclass
class ShopFilters:
    category: Category | None = None
    veg: str = ""
    spice: str = ""
    q: str = ""
    sort: str = DEFAULT_SORT

    @classmethod
    def from_request(cls, request, categories, category_slug=None):
        """Read the GET parameters, silently dropping values that are not valid choices.

        A category in the path (/shop/category/<slug>/) must exist and be active (else 404);
        ?category=<slug> is honoured when valid and ignored otherwise.
        """
        params = request.GET
        slug = category_slug or clean_param(params, "category")
        category = next((c for c in categories if c.slug == slug), None) if slug else None
        if category_slug and category is None:
            raise Http404("No such category.")
        veg = clean_param(params, "veg")
        spice = clean_param(params, "spice")
        sort = clean_param(params, "sort")
        return cls(
            category=category,
            veg=veg if veg in VEG_OPTIONS else "",
            spice=spice if spice in Product.SpiceLevel.values else "",
            q=clean_param(params, "q")[:MAX_SEARCH_LENGTH].strip(),
            sort=sort if sort in SORT_OPTIONS else DEFAULT_SORT,
        )

    @property
    def has_filters_besides_category(self):
        return bool(self.veg or self.spice or self.q)

    @property
    def is_filtered(self):
        return bool(self.category or self.veg or self.spice or self.q)

    def params(self, drop=()):
        """GET parameters for the current state (the category lives in the path), minus `drop`."""
        values = {
            "q": self.q,
            "veg": self.veg,
            "spice": self.spice,
            "sort": "" if self.sort == DEFAULT_SORT else self.sort,
        }
        return {key: value for key, value in values.items() if value and key not in drop}

    def url(self, drop=(), page=1):
        """This listing's URL without the `drop`ped filters. Page 1 never carries ?page=."""
        category = None if "category" in drop else self.category
        return shop_url(category, **self.params(drop), page=page if page > 1 else None)

    def chips(self):
        """Active filters as {"label", "remove_url"} for the removable chips above the results."""
        chips = []
        if self.category:
            chips.append({"label": self.category.name, "remove_url": self.url(drop=["category"])})
        if self.veg:
            chips.append({"label": VEG_OPTIONS[self.veg], "remove_url": self.url(drop=["veg"])})
        if self.spice:
            label = f"Spice: {Product.SpiceLevel(self.spice).label}"
            chips.append({"label": label, "remove_url": self.url(drop=["spice"])})
        if self.q:
            chips.append({"label": f"“{self.q}”", "remove_url": self.url(drop=["q"])})
        return chips

    def apply(self, products):
        if self.category:
            products = products.filter(category=self.category)
        if self.veg:
            products = products.filter(is_veg=self.veg == "1")
        if self.spice:
            products = products.filter(spice_level=self.spice)
        if self.q:
            products = products.filter(
                Q(name__icontains=self.q)
                | Q(short_description__icontains=self.q)
                | Q(ingredients__icontains=self.q)
            )
        return products.order_by(*SORT_OPTIONS[self.sort][1])


class ShopListView(ListView):
    """/shop/ and /shop/category/<slug>/ with filters, search, sorting and paging."""

    template_name = "catalog/shop.html"
    context_object_name = "products"
    paginate_by = 12

    def get(self, request, *args, **kwargs):
        self.categories = list(Category.objects.filter(is_active=True))
        self.filters = ShopFilters.from_request(request, self.categories, kwargs.get("slug"))
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        products = (
            Product.objects.active()
            .with_prices()
            .with_rating()
            .select_related("category")
            # Cards show the photo, the size labels and (from Phase 3) the default variant.
            .prefetch_related("images", "variants")
        )
        return self.filters.apply(products)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        filters = self.filters
        page_obj = context["page_obj"]
        paginator = page_obj.paginator
        context.update(
            {
                "categories": self.categories,
                "category_links": [
                    {
                        "category": category,
                        "url": shop_url(category, **filters.params()),
                        "is_current": category == filters.category,
                    }
                    for category in self.categories
                ],
                "all_products_url": shop_url(None, **filters.params()),
                "current_category": filters.category,
                "current_filters": {
                    "category": filters.category.slug if filters.category else "",
                    "veg": filters.veg,
                    "spice": filters.spice,
                    "q": filters.q,
                    "sort": filters.sort,
                },
                "is_filtered": filters.is_filtered,
                "has_filters_besides_category": filters.has_filters_besides_category,
                "active_filters": filters.chips(),
                # For links that keep every filter: {{ base_path }}?{{ querystring }}&page=2
                "base_path": filters.url(drop=["q", "veg", "spice", "sort"]),
                "querystring": urlencode(filters.params()),
                "pagination": {
                    "previous_url": (
                        filters.url(page=page_obj.previous_page_number())
                        if page_obj.has_previous()
                        else ""
                    ),
                    "next_url": (
                        filters.url(page=page_obj.next_page_number()) if page_obj.has_next() else ""
                    ),
                    "pages": [
                        {"number": number, "url": filters.url(page=number)}
                        if number != paginator.ELLIPSIS
                        else {"number": number, "url": ""}
                        for number in paginator.get_elided_page_range(
                            page_obj.number, on_each_side=1, on_ends=1
                        )
                    ],
                },
                "sort_options": [(key, label) for key, (label, _) in SORT_OPTIONS.items()],
                "spice_options": Product.SpiceLevel.choices,
                "veg_options": [("", "All"), ("1", "Veg"), ("0", "Non-veg")],
            }
        )
        return context


# Reviews a visitor can post per hour (per IP address, core.utils.over_limit): enough for a family
# reviewing several jars, too few for a spam run.
REVIEWS_PER_HOUR = 5
REVIEW_THANKS = "Thanks! Your review will appear after our team has checked it."
TOO_MANY_REVIEWS = "You've sent several reviews in a short time. Please try again in an hour."


class ProductDetailView(DetailView):
    template_name = "catalog/product_detail.html"
    context_object_name = "product"

    def get_queryset(self):
        # Inactive products, hidden categories and products without an active size give 404.
        return (
            Product.objects.active()
            .with_rating()
            .select_related("category")
            .prefetch_related("images", "variants")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        product = self.object
        context["variants"] = product.active_variants
        context["default_variant"] = product.default_variant
        context["images"] = images = list(product.images.all())
        context["approved_reviews"] = product.reviews.filter(is_approved=True)[:10]
        if "review_form" not in context:
            context["review_form"] = ReviewForm(product=product, user=self.request.user)
        config = self.request.site_config
        context["share_image_url"] = seo.share_image_url(config, product)
        context["structured_data"] = [
            seo.product_data(product, config, images),
            seo.product_breadcrumbs(product),
        ]
        return context


class ReviewCreateView(ProductDetailView):
    """POST /shop/<slug>/review/: saves an unapproved review, then back to the product page.

    A form with mistakes shows the product page again with the errors (status 200); a rate-limited
    visitor gets it with a message (429). A filled-in honeypot looks like success but saves
    nothing. GET is not allowed (405).
    """

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        self.object = product = self.get_object()
        form = ReviewForm(request.POST, product=product, user=request.user)
        if over_limit("review", request, REVIEWS_PER_HOUR, 60 * 60):
            form.is_valid()  # keep what they typed on the page
            context = self.get_context_data(review_form=form, review_message=TOO_MANY_REVIEWS)
            return self.render_to_response(context, status=429)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(review_form=form))
        if not form.is_spam:
            try:
                with transaction.atomic():
                    form.save()
            except IntegrityError:
                # Two posts for the same email at once: the database's unique rule caught it.
                form.add_error(None, ALREADY_REVIEWED)
                return self.render_to_response(self.get_context_data(review_form=form))
        # "at-review-feedback": static/js/main.js shows the thanks next to the form.
        messages.success(request, REVIEW_THANKS, extra_tags="at-review-feedback")
        return redirect(f"{product.get_absolute_url()}#reviews")
