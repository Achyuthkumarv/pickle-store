"""Customer accounts: register, log in and out, passwords, the account pages and the address book.

Accounts are optional: guest checkout stays the default and nothing here is needed to buy.
Every page of a signed-in customer uses LoginRequiredMixin (leftmost, as the docs ask:
https://docs.djangoproject.com/en/5.2/topics/auth/default/#the-loginrequiredmixin-mixin), is never
cached and is kept out of search engines (orders.views.private_page). Orders and addresses are
always looked up through request.user, so another customer's order number or address id is a 404.

Orders a customer placed as a guest are never attached to their account by matching the email:
the email is not verified, so anyone could register someone else's address and read their orders.
Only orders placed while logged in (Order.user) appear here.

Login, password reset and registration POSTs are rate limited (core.utils.over_limit): per
visitor, and for login also per account (accounts.throttle, shared with the admin's login page),
with one message that never says whether an account exists. Views that receive passwords hide
them from error reports (sensitive_post_parameters; Django's own login, reset and change views
already do).
"""

from urllib.parse import urlsplit

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth import views as auth_views
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import NON_FIELD_ERRORS
from django.db import IntegrityError, transaction
from django.http import HttpResponseRedirect
from django.shortcuts import redirect
from django.urls import Resolver404, resolve, reverse, reverse_lazy
from django.utils.decorators import method_decorator
from django.utils.http import urlencode
from django.views import View
from django.views.decorators.debug import sensitive_post_parameters
from django.views.generic import (
    CreateView,
    DeleteView,
    DetailView,
    FormView,
    ListView,
    TemplateView,
    UpdateView,
)
from django.views.generic.detail import SingleObjectMixin

from core.utils import over_limit, safe_redirect_url
from orders.emails import absolute_url
from orders.models import Order
from orders.views import order_page_context, private_page

from . import services
from .forms import (
    AddressForm,
    LoginForm,
    PasswordChangeForm,
    PasswordResetForm,
    ProfileForm,
    RegisterForm,
    SetPasswordForm,
    email_taken,
    taken_error,
    valid_email_or_blank,
)
from .models import EMAIL_TAKEN_CODE, Address
from .throttle import TOO_MANY

# Rate limits: attempts per visitor (IP) per window (seconds). Login's are in accounts.throttle.
RESET_LIMIT = 5
RESET_WINDOW = 15 * 60
REGISTER_LIMIT = 10
REGISTER_WINDOW = 60 * 60
TOO_MANY_RESETS = "Too many password reset requests. Please wait a few minutes and try again."
TOO_MANY_SIGNUPS = "Too many sign-up attempts. Please wait a few minutes and try again."

RECENT_ORDERS = 5


class PrivatePageMixin:
    """Never cached, not indexed: orders.views.private_page around the whole view."""

    @method_decorator(private_page)
    def dispatch(self, request, *args, **kwargs):
        return super().dispatch(request, *args, **kwargs)


# Account pages that are never where logging in or signing up leads: a signed-in visitor on the
# login page is sent on to `next` (a loop, which Django's LoginView refuses with an error), the
# others would log out, ask to log in again, or answer 405 to the GET (POST-only).
NOT_AFTER_LOGIN = {
    "login",
    "logout",
    "register",
    "password_reset",
    "password_reset_done",
    "password_reset_confirm",
    "password_reset_complete",
    "address_default",
}


def _next_url(request):
    """The ?next= (or posted next) page when it is on this site and not one of NOT_AFTER_LOGIN,
    else "" (the caller's default page)."""
    url = safe_redirect_url(request, request.POST.get("next") or request.GET.get("next", ""))
    if not url:
        return ""
    try:
        match = resolve(urlsplit(url).path)
    except Resolver404:
        return url
    if match.namespace == "accounts" and match.url_name in NOT_AFTER_LOGIN:
        return ""
    return url


def _with_next(url, next_url):
    return f"{url}?{urlencode({'next': next_url})}" if next_url else url


def _is_checkout(url):
    return bool(url) and urlsplit(url).path == reverse("orders:checkout")


class AuthLinksMixin:
    """Links between the log in, register and password pages that keep ?next=."""

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        next_url = _next_url(self.request)
        context.update(
            {
                "next_url": next_url,
                "login_url": _with_next(reverse("accounts:login"), next_url),
                "register_url": _with_next(reverse("accounts:register"), next_url),
                "reset_url": _with_next(reverse("accounts:password_reset"), next_url),
                # Came from checkout: they can go back and buy without an account.
                "guest_checkout_url": next_url if _is_checkout(next_url) else "",
            }
        )
        return context


# ---------- Log in, log out, register ----------


@method_decorator(private_page, name="dispatch")
class LoginView(AuthLinksMixin, auth_views.LoginView):
    """Django's LoginView (it already hides the password from error reports and is never
    cached): a signed-in visitor is sent straight on (redirect_authenticated_user), `next` is
    checked by _next_url() so it never leads back to the login page, and LoginForm counts every
    attempt (accounts.throttle; a rate-limited one answers 429). login() sends user_logged_in,
    which merges the guest cart into theirs (cart.signals)."""

    template_name = "registration/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True

    def get_redirect_url(self):
        return _next_url(self.request)

    def form_invalid(self, form):
        response = super().form_invalid(form)
        if form.has_error(NON_FIELD_ERRORS, TOO_MANY):
            response.status_code = 429
        return response


class LogoutView(auth_views.LogoutView):
    """POST only (Django 5 refuses GET with 405); the header and the account pages use a small
    form. Afterwards: LOGOUT_REDIRECT_URL (the home page)."""

    def get_redirect_url(self):
        return _next_url(self.request)

    def post(self, request, *args, **kwargs):
        response = super().post(request, *args, **kwargs)
        messages.info(request, "You've been logged out.")
        return response


@method_decorator(sensitive_post_parameters("password1", "password2"), name="dispatch")
@method_decorator(private_page, name="dispatch")
class RegisterView(AuthLinksMixin, FormView):
    template_name = "accounts/register.html"
    form_class = RegisterForm

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return HttpResponseRedirect(self.get_success_url())
        return super().dispatch(request, *args, **kwargs)

    def get_initial(self):
        # "Create an account" on a guest's order page links here with ?email=<the order's email>.
        initial = super().get_initial()
        email = valid_email_or_blank(self.request.GET.get("email", ""))
        if email:
            initial["email"] = email
        return initial

    def post(self, request, *args, **kwargs):
        if over_limit("register", request, REGISTER_LIMIT, REGISTER_WINDOW):
            form = self.get_form_class()(initial=self.get_initial())
            context = self.get_context_data(form=form, too_many=TOO_MANY_SIGNUPS)
            return self.render_to_response(context, status=429)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        if form.is_spam:
            # Look like a success to the bot, but create nothing and log nobody in.
            return HttpResponseRedirect(self.get_success_url())
        email = form.cleaned_data["email"]
        try:
            with transaction.atomic():  # a savepoint: the request can go on after a refusal
                user = form.save()
        except IntegrityError:
            # Another sign-up for this email won the race between the form's check and this save
            # (a double tap, or two people at once): the same answer the check gives.
            if not email_taken(email):
                raise
            form.add_error("email", taken_error())
            return self.form_invalid(form)
        # Sends user_logged_in: the guest cart in this session becomes the new customer's cart.
        login(self.request, user)
        messages.success(self.request, f"Welcome, {user.greeting_name}! Your account is ready.")
        return HttpResponseRedirect(self.get_success_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        form = context["form"]
        # An email that already has an account: links to log in or reset the password.
        context["email_taken"] = form.is_bound and form.has_error("email", EMAIL_TAKEN_CODE)
        return context

    def get_success_url(self):
        return _next_url(self.request) or reverse("accounts:dashboard")


# ---------- Passwords ----------


def _link_lifetime():
    """How long a reset link works (settings.PASSWORD_RESET_TIMEOUT), e.g. "3 days"."""
    seconds = settings.PASSWORD_RESET_TIMEOUT
    if seconds >= 24 * 60 * 60:
        count, unit = seconds // (24 * 60 * 60), "day"
    else:
        count, unit = max(1, seconds // (60 * 60)), "hour"
    return f"{count} {unit}{'' if count == 1 else 's'}"


@method_decorator(private_page, name="dispatch")
class PasswordResetView(AuthLinksMixin, auth_views.PasswordResetView):
    """Django's reset flow, with our templates, a text and an HTML email, and links built for
    settings.SITE_URL. The page says the same whether or not the email has an account."""

    form_class = PasswordResetForm
    template_name = "registration/password_reset_form.html"
    email_template_name = "registration/password_reset_email.txt"
    html_email_template_name = "registration/password_reset_email.html"
    subject_template_name = "registration/password_reset_subject.txt"

    def get_success_url(self):
        # The "Back to log in" link on the next page keeps the visitor's `next`.
        return _with_next(reverse("accounts:password_reset_done"), _next_url(self.request))

    def post(self, request, *args, **kwargs):
        if over_limit("password-reset", request, RESET_LIMIT, RESET_WINDOW):
            context = self.get_context_data(form=self.get_form_class()(), too_many=TOO_MANY_RESETS)
            return self.render_to_response(context, status=429)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        # The link in the email points at the public site (SITE_URL: https://<domain> in
        # production, http://localhost:8000 in development), never at this request's Host header.
        # extra_email_context "can be used to override default template context values listed
        # below e.g. domain": https://docs.djangoproject.com/en/5.2/topics/auth/default/#django.contrib.auth.views.PasswordResetView
        config = self.request.site_config
        context = {
            "site_name": config.store_name,
            "site_config": config,
            "site_url": absolute_url("/"),
            "login_url": absolute_url(reverse("accounts:login")),
            "reset_url": absolute_url(reverse("accounts:password_reset")),
            "contact_url": absolute_url(reverse("core:contact")),
            "link_lifetime": _link_lifetime(),
        }
        site = urlsplit(settings.SITE_URL)
        if site.netloc:  # else (a SITE_URL without scheme and host) Django's request-based values
            context.update(protocol=site.scheme or "https", domain=site.netloc)
        self.extra_email_context = context
        return super().form_valid(form)


@method_decorator(private_page, name="dispatch")
class PasswordResetDoneView(AuthLinksMixin, auth_views.PasswordResetDoneView):
    template_name = "registration/password_reset_done.html"


@method_decorator(private_page, name="dispatch")
class PasswordResetConfirmView(auth_views.PasswordResetConfirmView):
    form_class = SetPasswordForm
    template_name = "registration/password_reset_confirm.html"
    success_url = reverse_lazy("accounts:password_reset_complete")


@method_decorator(private_page, name="dispatch")
class PasswordResetCompleteView(auth_views.PasswordResetCompleteView):
    template_name = "registration/password_reset_complete.html"


class PasswordChangeView(LoginRequiredMixin, PrivatePageMixin, auth_views.PasswordChangeView):
    # Not registration/password_change_form.html: the admin's own "Change password" page
    # (/manage/password_change/) renders that name, and must keep the admin's look.
    form_class = PasswordChangeForm
    template_name = "accounts/password_change_form.html"
    success_url = reverse_lazy("accounts:password_change_done")


class PasswordChangeDoneView(
    LoginRequiredMixin, PrivatePageMixin, auth_views.PasswordChangeDoneView
):
    template_name = "accounts/password_change_done.html"


# ---------- The account pages ----------


class DashboardView(LoginRequiredMixin, PrivatePageMixin, TemplateView):
    template_name = "accounts/dashboard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        orders = Order.objects.filter(user=user).prefetch_related("items")
        context.update(
            {
                "recent_orders": list(orders[:RECENT_ORDERS]),
                "order_count": orders.count(),
                "default_address": user.addresses.first(),  # the default sorts first
                "address_count": user.addresses.count(),
            }
        )
        return context


def _pagination(request, page_obj):
    """The links includes/pagination.html expects (page 1 without ?page=)."""
    path = request.path

    def url(number):
        return path if number == 1 else f"{path}?{urlencode({'page': number})}"

    paginator = page_obj.paginator
    return {
        "previous_url": url(page_obj.previous_page_number()) if page_obj.has_previous() else "",
        "next_url": url(page_obj.next_page_number()) if page_obj.has_next() else "",
        "pages": [
            {"number": number, "url": "" if number == paginator.ELLIPSIS else url(number)}
            for number in paginator.get_elided_page_range(
                page_obj.number, on_each_side=1, on_ends=1
            )
        ],
    }


class OrderListView(LoginRequiredMixin, PrivatePageMixin, ListView):
    template_name = "accounts/orders.html"
    context_object_name = "orders"
    paginate_by = 10

    def get_queryset(self):
        return Order.objects.filter(user=self.request.user).prefetch_related("items")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["pagination"] = _pagination(self.request, context["page_obj"])
        return context


class OrderDetailView(LoginRequiredMixin, PrivatePageMixin, DetailView):
    """The customer's own order, without the secret token: the same page as the emailed link
    (orders/detail.html). Another customer's order number is a 404."""

    template_name = "orders/detail.html"
    slug_field = "number"
    slug_url_kwarg = "number"

    def get_queryset(self):
        return Order.objects.filter(user=self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(order_page_context(self.request, self.object))
        context["in_account"] = True
        return context


class ProfileUpdateView(LoginRequiredMixin, PrivatePageMixin, UpdateView):
    template_name = "accounts/profile.html"
    form_class = ProfileForm
    success_url = reverse_lazy("accounts:dashboard")

    def get_object(self, queryset=None):
        return self.request.user

    def form_valid(self, form):
        messages.success(self.request, "Your details have been saved.")
        return super().form_valid(form)


# ---------- Address book ----------


class CustomerAddressMixin:
    """Only the signed-in customer's own addresses: any other id is a 404."""

    model = Address
    success_url = reverse_lazy("accounts:addresses")

    def get_queryset(self):
        return Address.objects.filter(user=self.request.user)


class AddressListView(LoginRequiredMixin, PrivatePageMixin, CustomerAddressMixin, ListView):
    template_name = "accounts/addresses.html"
    context_object_name = "addresses"


class AddressCreateView(LoginRequiredMixin, PrivatePageMixin, CustomerAddressMixin, CreateView):
    template_name = "accounts/address_form.html"
    form_class = AddressForm

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        if not self.get_queryset().exists():
            del form.fields["is_default"]  # the first address is the default anyway
        return form

    def form_valid(self, form):
        form.instance.user = self.request.user
        if "is_default" not in form.fields:
            form.instance.is_default = True
        messages.success(self.request, "Address saved.")
        return super().form_valid(form)


class AddressUpdateView(LoginRequiredMixin, PrivatePageMixin, CustomerAddressMixin, UpdateView):
    template_name = "accounts/address_form.html"
    form_class = AddressForm

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        if self.object.is_default:
            del form.fields["is_default"]  # stays the default until another one is chosen
        return form

    def form_valid(self, form):
        messages.success(self.request, "Address saved.")
        return super().form_valid(form)


class AddressDeleteView(LoginRequiredMixin, PrivatePageMixin, CustomerAddressMixin, DeleteView):
    """GET asks for confirmation; only the POST deletes."""

    template_name = "accounts/address_confirm_delete.html"
    context_object_name = "address"

    def form_valid(self, form):
        services.delete_address(self.object)
        messages.success(self.request, "Address deleted.")
        return HttpResponseRedirect(self.get_success_url())


class AddressSetDefaultView(
    LoginRequiredMixin, PrivatePageMixin, CustomerAddressMixin, SingleObjectMixin, View
):
    """POST only: make this the default address."""

    http_method_names = ["post"]

    def handle_no_permission(self):
        # Logged out meanwhile (an expired session): after logging in, back to the address book,
        # not to this address, which only answers POST (a GET would be a 405).
        if self.request.user.is_authenticated:
            return super().handle_no_permission()
        return auth_views.redirect_to_login(
            reverse("accounts:addresses"), self.get_login_url(), self.get_redirect_field_name()
        )

    def post(self, request, *args, **kwargs):
        address = services.make_default(self.get_object())
        messages.success(
            request, f"{address.full_name}, {address.city} is now your default address."
        )
        return redirect("accounts:addresses")
