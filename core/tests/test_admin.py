from pathlib import Path

import pytest
from django.contrib.staticfiles import finders

from core.models import ContactMessage

pytestmark = pytest.mark.django_db


def test_admin_login_page_uses_store_header(client):
    response = client.get("/manage/login/")

    assert response.status_code == 200
    assert "Pickle Store admin" in response.content.decode()


def test_admin_index_redirects_anonymous_users_to_login(client):
    response = client.get("/manage/")

    assert response.status_code == 302
    assert response.url.startswith("/manage/login/")


def test_admin_index_shows_dashboard_title(admin_client):
    response = admin_client.get("/manage/")

    assert response.status_code == 200
    assert "Dashboard" in response.content.decode()


def test_contact_messages_can_be_marked_read(admin_client):
    message = ContactMessage.objects.create(name="A", email="a@example.com", message="Hi")

    response = admin_client.post(
        "/manage/core/contactmessage/",
        {"action": "mark_read", "_selected_action": [message.pk]},
    )

    assert response.status_code == 302
    message.refresh_from_db()
    assert message.is_read is True


# ---------- Phase 7: the store's admin look, menu order and settings page ----------


def test_the_header_and_tab_show_the_store_name_from_the_settings(admin_client, client):
    from core.models import SiteConfig

    config = SiteConfig.get()
    config.store_name = "Amma's Pickles"
    config.save()

    page = admin_client.get("/manage/").content.decode()
    login = client.get("/manage/login/").content.decode()

    assert "Amma&#x27;s Pickles admin</a></div>" in page
    assert "<title>Dashboard | Amma&#x27;s Pickles</title>" in page
    assert "Amma&#x27;s Pickles admin" in login


def test_the_admin_uses_the_shop_colours_in_light_and_dark_mode(admin_client):
    content = admin_client.get("/manage/").content.decode()
    # The palette sits at the top of static/css/admin.css (no colours in templates).
    palette = Path(finders.find("css/admin.css")).read_text()

    assert 'html[data-theme="light"], :root {\n  --primary: #3F6B2F;' in palette
    assert "@media (prefers-color-scheme: dark) {\n  :root {\n    --primary: #4E7F3B;" in palette
    assert 'html[data-theme="dark"] {\n  --primary: #4E7F3B;' in palette
    assert "/static/css/admin.css" in content and "/static/js/admin.js" in content
    assert '<img class="store-brand-mark" src="/favicon.svg"' in content


def test_the_menu_lists_orders_first_and_names_things_plainly(admin_client):
    app_list = admin_client.get("/manage/").context["app_list"]

    assert [app["app_label"] for app in app_list] == [
        "orders",
        "notifications",
        "catalog",
        "accounts",
        "cart",
        "core",
        "payments",
        "auth",
    ]
    names = {app["app_label"]: [model["name"] for model in app["models"]] for app in app_list}
    assert names["catalog"] == ["Products", "Stock & prices (sizes)", "Categories", "Reviews"]
    assert names["core"] == ["Site configuration", "Contact messages", "Pages", "Testimonials"]
    assert names["cart"] == ["Coupons", "Carts"]
    assert names["notifications"] == ["WhatsApp messages from customers", "WhatsApp updates"]
    assert [app["name"] for app in app_list][:7] == [
        "Orders",
        "WhatsApp",
        "Catalog",
        "Customers & staff",
        "Coupons & carts",
        "Site content & settings",
        "Payments",
    ]
    # One app's own page keeps working with the new order.
    assert admin_client.get("/manage/catalog/").context["app_list"][0]["app_label"] == "catalog"


def test_the_settings_link_opens_the_settings_form_in_plain_sections(admin_client):
    from core.models import SiteConfig

    SiteConfig.get()

    response = admin_client.get("/manage/core/siteconfig/")
    page = admin_client.get("/manage/core/siteconfig/1/change/")

    assert response.status_code == 302 and response.url == "/manage/core/siteconfig/1/change/"
    assert [fieldset.name for fieldset in page.context["adminform"]] == [
        "Store",
        "Look and feel",
        "Contact",
        "Legal: FSSAI and GST",
        "Delivery and Cash on Delivery",
        "Social media and analytics",
        "Announcement bar and store status",
        "WhatsApp order updates",
    ]
    content = page.content.decode()
    assert "Food sellers must show it: it is printed on invoices" in content
    assert "Untick to pause orders, e.g. while you are away" in content
    form = page.context["adminform"].form
    assert set(form.fields) == {field.name for field in SiteConfig._meta.fields} - {
        "id",
        "theme_version",  # not editable: bumped on every save
    }


def test_a_contact_message_is_read_only_and_marked_read_when_opened(admin_client):
    message = ContactMessage.objects.create(
        name="Asha", email="asha@example.com", phone="9876543210", message="Do you ship to Pune?"
    )

    page = admin_client.get(f"/manage/core/contactmessage/{message.pk}/change/")

    message.refresh_from_db()
    assert message.is_read is True
    content = page.content.decode()
    assert 'name="_save"' not in content  # nothing to edit
    assert "Do you ship to Pune?" in content
    assert 'href="mailto:asha@example.com?subject=Your%20message%20to%20Pickle%20Store"' in content
    assert 'href="tel:+919876543210">Call +91 98765 43210</a>' in content
    assert 'href="https://wa.me/919876543210">WhatsApp</a>' in content
    assert (
        admin_client.post(
            f"/manage/core/contactmessage/{message.pk}/change/", {"is_read": ""}
        ).status_code
        == 403
    )


def test_opening_a_message_without_the_change_permission_leaves_it_unread(
    client, django_user_model
):
    from django.contrib.auth.models import Permission

    viewer = django_user_model.objects.create_user("viewer@example.com", "pw", is_staff=True)
    viewer.user_permissions.add(Permission.objects.get(codename="view_contactmessage"))
    client.force_login(viewer)
    message = ContactMessage.objects.create(name="A", email="a@example.com", message="Hi")

    assert client.get(f"/manage/core/contactmessage/{message.pk}/change/").status_code == 200

    message.refresh_from_db()
    assert message.is_read is False
