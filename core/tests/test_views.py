import re

import pytest
from django.conf import settings
from django.core.management import call_command
from django.urls import reverse

from core import models as core_models  # a bare `Testimonial` name would be collected by pytest
from core.models import ContactMessage, Page, SiteConfig

pytestmark = pytest.mark.django_db

CONTACT_DATA = {
    "name": "Asha Rao",
    "email": "asha@example.com",
    "phone": "98765 43210",
    "message": "Do you ship to Pune?",
}


def test_home_ok_and_shows_store_name(client):
    config = SiteConfig.get()
    config.store_name = "Amma's Kitchen Pickles"
    config.save()

    response = client.get(reverse("core:home"))

    assert response.status_code == 200
    assert "Amma&#x27;s Kitchen Pickles" in response.content.decode()


def test_home_links_to_shop_and_policies(client):
    content = client.get(reverse("core:home")).content.decode()

    assert 'href="/shop/"' in content
    for slug in ("shipping-policy", "refund-policy", "privacy-policy", "terms"):
        assert f'href="/p/{slug}/"' in content


def test_about_page_ok(client):
    response = client.get(reverse("core:about"))

    assert response.status_code == 200
    assert "Our story" in response.content.decode()


def test_contact_page_has_form_with_csrf_token(client):
    response = client.get(reverse("core:contact"))

    assert response.status_code == 200
    assert "csrfmiddlewaretoken" in response.content.decode()


def test_contact_post_creates_message_and_emails_support(client, mailoutbox):
    config = SiteConfig.get()
    config.support_email = "support@example.com"
    config.save()

    response = client.post(reverse("core:contact"), CONTACT_DATA)

    assert response.status_code == 302
    assert response.url == reverse("core:contact")
    message = ContactMessage.objects.get()
    assert message.email == "asha@example.com"
    assert message.is_read is False
    assert len(mailoutbox) == 1
    email = mailoutbox[0]
    assert email.to == ["support@example.com"]
    assert email.reply_to == ["asha@example.com"]
    assert "Asha Rao" in email.subject
    assert "Do you ship to Pune?" in email.body
    assert email.alternatives[0][1] == "text/html"


def test_contact_success_message_shown_after_redirect(client):
    response = client.post(reverse("core:contact"), CONTACT_DATA, follow=True)

    assert "Thanks, we&#x27;ve received your message." in response.content.decode()


def test_contact_honeypot_pretends_success_but_saves_and_sends_nothing(client, mailoutbox):
    config = SiteConfig.get()
    config.support_email = "support@example.com"
    config.save()

    response = client.post(
        reverse("core:contact"), {**CONTACT_DATA, "website": "http://spam.example"}, follow=True
    )

    assert response.redirect_chain == [(reverse("core:contact"), 302)]
    assert "Thanks, we&#x27;ve received your message." in response.content.decode()
    assert ContactMessage.objects.count() == 0
    assert len(mailoutbox) == 0


def test_contact_honeypot_field_is_hidden_from_people(client):
    content = client.get(reverse("core:contact")).content.decode()

    assert re.search(r'<div class="hp-field" aria-hidden="true">', content)
    assert re.search(r'<input[^>]*name="website"[^>]*tabindex="-1"', content) or re.search(
        r'<input[^>]*tabindex="-1"[^>]*name="website"', content
    )


def test_error_and_help_ids_match_aria_describedby(client):
    response = client.post(reverse("core:contact"), {**CONTACT_DATA, "email": "not-an-email"})
    content = response.content.decode()

    email_input = re.search(r'<input[^>]*name="email"[^>]*>', content).group(0)
    assert 'aria-invalid="true"' in email_input
    assert 'aria-describedby="id_email_error"' in email_input
    assert 'id="id_email_error"' in content
    for described in re.findall(r'aria-describedby="([^"]+)"', content):
        for element_id in described.split():
            assert f'id="{element_id}"' in content, f"dangling aria-describedby: {element_id}"


def test_contact_falls_back_to_order_alert_email(client, mailoutbox):
    config = SiteConfig.get()
    config.order_alert_email = "owner@example.com"
    config.save()

    client.post(reverse("core:contact"), CONTACT_DATA)

    assert [m.to for m in mailoutbox] == [["owner@example.com"]]


def test_contact_without_store_email_still_saves_message(client, mailoutbox):
    response = client.post(reverse("core:contact"), CONTACT_DATA, follow=True)

    assert "Thanks, we&#x27;ve received your message." in response.content.decode()
    assert ContactMessage.objects.count() == 1
    assert len(mailoutbox) == 0


def test_contact_details_card_hidden_until_something_is_configured(client):
    assert "Other ways to reach us" not in client.get(reverse("core:contact")).content.decode()

    config = SiteConfig.get()
    config.phone = "+91 98765 43210"
    config.save()

    content = client.get(reverse("core:contact")).content.decode()
    assert "Other ways to reach us" in content
    assert 'href="tel:+919876543210"' in content


def test_contact_email_failure_does_not_lose_message(client, settings):
    settings.EMAIL_BACKEND = "core.tests.failing_email_backend.FailingBackend"
    config = SiteConfig.get()
    config.support_email = "support@example.com"
    config.save()

    response = client.post(reverse("core:contact"), CONTACT_DATA)

    assert response.status_code == 302
    assert ContactMessage.objects.count() == 1


def test_contact_newline_in_name_does_not_break_email(client, mailoutbox):
    config = SiteConfig.get()
    config.support_email = "support@example.com"
    config.save()

    client.post(reverse("core:contact"), {**CONTACT_DATA, "name": "Asha\nRao"})

    assert len(mailoutbox) == 1
    assert "\n" not in mailoutbox[0].subject


def test_contact_invalid_post_shows_errors(client, mailoutbox):
    response = client.post(
        reverse("core:contact"), {**CONTACT_DATA, "email": "not-an-email", "phone": "call me"}
    )

    assert response.status_code == 200
    content = response.content.decode()
    assert "Enter a valid email address." in content
    assert "Enter a valid phone number" in content
    assert ContactMessage.objects.count() == 0
    assert len(mailoutbox) == 0


def test_policy_page_ok_after_seed_site(client):
    call_command("seed_site")

    response = client.get(reverse("core:page", kwargs={"slug": "privacy-policy"}))

    assert response.status_code == 200
    assert "Privacy Policy" in response.content.decode()


def test_unpublished_page_returns_404(client):
    Page.objects.create(slug="draft", title="Draft", body="<p>Soon</p>", is_published=False)

    response = client.get(reverse("core:page", kwargs={"slug": "draft"}))

    assert response.status_code == 404


def test_missing_page_returns_404(client):
    assert client.get("/p/does-not-exist/").status_code == 404


def test_unknown_url_uses_branded_404_template(client):
    response = client.get("/no-such-page/")

    assert response.status_code == 404
    assert "This jar seems to be empty" in response.content.decode()


def test_robots_txt_is_plain_text(client):
    response = client.get("/robots.txt")

    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/plain")
    content = response.content.decode()
    assert "Disallow: /manage/" in content
    # The public address from settings, not the Host the request came in on.
    assert f"Sitemap: {settings.SITE_URL.rstrip('/')}/sitemap.xml" in content


def test_announcement_bar_only_when_text_set(client):
    assert 'class="announcement"' not in client.get("/").content.decode()

    config = SiteConfig.get()
    config.announcement_text = "Mango season is here!"
    config.save()

    content = client.get("/").content.decode()
    assert 'class="announcement"' in content
    assert "Mango season is here!" in content


def test_footer_shows_whatsapp_and_fssai_when_configured(client):
    config = SiteConfig.get()
    config.whatsapp_number = "+91 98765 43210"
    config.fssai_number = "12345678901234"
    config.save()

    content = client.get("/").content.decode()

    assert "https://wa.me/919876543210" in content
    assert 'class="wa-float"' in content
    assert '<aside aria-label="Chat on WhatsApp">' in content
    assert '<body class="has-wa-float">' in content
    assert "FSSAI Lic. No. 12345678901234" in content


def test_footer_hides_whatsapp_and_fssai_when_empty(client):
    content = client.get("/").content.decode()

    assert "wa.me" not in content
    assert "has-wa-float" not in content
    assert "FSSAI" not in content


def test_pages_start_without_js_class_for_the_no_script_nav(client):
    content = client.get("/").content.decode()

    assert '<html lang="en" class="no-js" data-theme="light" data-motion="subtle"' in content
    assert 'replace("no-js", "js")' in content


def test_testimonials_section_hidden_when_empty(client):
    core_models.Testimonial.objects.create(name="Hidden", text="Not active", is_active=False)

    content = client.get("/").content.decode()

    assert "What our customers say" not in content


def test_testimonials_section_lists_active_testimonials(client):
    core_models.Testimonial.objects.create(
        name="Meera", city="Hyderabad", text="Just like home!", rating=4
    )

    content = client.get("/").content.decode()

    assert "What our customers say" in content
    assert "Just like home!" in content
    assert 'aria-label="Rated 4 out of 5"' in content
