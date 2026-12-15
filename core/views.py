from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse_lazy
from django.utils.html import format_html
from django.views.decorators.cache import cache_control
from django.views.generic import DetailView, FormView, TemplateView

from catalog.models import Category, Product, Review

from .emails import send_contact_notification
from .forms import ContactForm
from .models import Page, Testimonial

# Quotes in the home page's "What our customers say": testimonials first, then featured reviews.
HOME_QUOTES = 6


class HomeView(TemplateView):
    template_name = "core/home.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["featured_products"] = (
            Product.objects.active()
            .filter(is_featured=True)
            .with_prices()
            .with_rating()
            .select_related("category")
            .prefetch_related("images", "variants")
            # Aggregate annotations add a GROUP BY, which drops Meta.ordering:
            # https://docs.djangoproject.com/en/5.2/ref/models/options/#ordering
            .order_by("-created_at", "-pk")[:8]
        )
        context["categories"] = Category.objects.filter(is_active=True)
        testimonials = list(Testimonial.objects.filter(is_active=True)[:HOME_QUOTES])
        context["testimonials"] = testimonials
        # Approved reviews that staff featured, of products customers can still see.
        context["featured_reviews"] = list(
            Review.objects.filter(
                is_approved=True, is_featured=True, product__in=Product.objects.active()
            )
            .select_related("product")
            .order_by("-created_at")[: max(0, HOME_QUOTES - len(testimonials))]
        )
        return context


class AboutView(TemplateView):
    template_name = "core/about.html"


class ContactView(FormView):
    template_name = "core/contact.html"
    form_class = ContactForm
    success_url = reverse_lazy("core:contact")

    success_message = "Thanks, we've received your message."

    def form_valid(self, form):
        if form.is_spam:
            # Look exactly like a success to the bot, but store and send nothing.
            messages.success(self.request, self.success_message)
            return redirect(self.get_success_url())
        contact = form.save()
        send_contact_notification(contact)
        messages.success(self.request, self.success_message)
        return super().form_valid(form)


class PageDetailView(DetailView):
    template_name = "core/page.html"
    context_object_name = "page"

    def get_object(self, queryset=None):
        return get_object_or_404(Page, slug=self.kwargs["slug"], is_published=True)


robots_txt = TemplateView.as_view(template_name="robots.txt", content_type="text/plain")


@cache_control(max_age=60 * 60 * 24, public=True)
def favicon(request):
    """The browser-tab icon when the owner hasn't uploaded one: the store's first letter on the
    theme's primary colour. Templates link it with ?v=<theme_version>, so a new theme shows at
    once despite the day-long cache."""
    from .theme import build

    config = request.site_config
    theme = build(config)
    tokens = theme.dark if theme.settings.color_mode == "dark" else theme.light
    initial = (config.store_name.strip()[:1] or "S").upper()
    svg = format_html(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<rect width="64" height="64" rx="{}" fill="{}"/>'
        '<text x="32" y="44" text-anchor="middle" font-family="Georgia, serif" font-size="38" '
        'font-weight="700" fill="{}">{}</text></svg>',
        {"sharp": 4, "soft": 14, "round": 32}[theme.settings.radius],
        tokens["--primary"],
        tokens["--on-primary"],
        initial,
    )
    return HttpResponse(svg, content_type="image/svg+xml")
