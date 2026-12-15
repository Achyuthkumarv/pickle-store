"""WhatsApp tests: the orders app's fixtures (a store, a pickle, customers), WhatsApp settings
for a connected store, and a fake Cloud API. Tests never reach graph.facebook.com."""

from types import SimpleNamespace

import pytest

from core.models import SiteConfig
from notifications import whatsapp
from orders.tests.conftest import (  # noqa: F401, F811  (pytest fixtures, used by name)
    _empty_cache,
    _site_url,
    _temporary_media_root,
    config,
    customer,
    large,
    mango,
    medium,
    small,
    staff_client,
    staff_user,
)

APP_SECRET = "test-app-secret"
VERIFY_TOKEN = "test-verify-token"
NUMBER_ID = "109876543210"


@pytest.fixture(autouse=True)
def _no_real_whatsapp(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("A test tried to call the real WhatsApp API.")

    monkeypatch.setattr(whatsapp.requests, "post", refuse)


@pytest.fixture
def connected(settings):
    """The server has the WhatsApp Business details."""
    settings.WHATSAPP_ACCESS_TOKEN = "test-access-token"
    settings.WHATSAPP_PHONE_NUMBER_ID = NUMBER_ID
    settings.WHATSAPP_APP_SECRET = APP_SECRET
    settings.WHATSAPP_VERIFY_TOKEN = VERIFY_TOKEN
    settings.WHATSAPP_API_VERSION = "v25.0"
    settings.WHATSAPP_TEMPLATE_LANGUAGE = "en"
    return settings


@pytest.fixture
def whatsapp_on(config, connected):  # noqa: F811
    """Connected, and switched on in Site configuration."""
    SiteConfig.objects.filter(pk=config.pk).update(whatsapp_updates_enabled=True)
    config.refresh_from_db()
    return config


class FakeCloudAPI:
    """Records each request and answers with the next queued reply (default: accepted)."""

    def __init__(self):
        self.calls = []
        self.replies = []
        self.count = 0

    def reply(self, status=200, body=None, raises=None):
        self.replies.append((status, body, raises))

    def fail(self, code, message="Error", details="", status=400):
        body = {"error": {"message": message, "code": code, "error_data": {"details": details}}}
        self.reply(status, body)

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        status, body, raises = self.replies.pop(0) if self.replies else (200, None, None)
        if raises is not None:
            raise raises
        if body is None:
            self.count += 1
            body = {
                "messaging_product": "whatsapp",
                "contacts": [{"input": json["to"], "wa_id": json["to"]}],
                "messages": [{"id": f"wamid.TEST{self.count:04d}", "message_status": "accepted"}],
            }
        return SimpleNamespace(status_code=status, json=lambda: body)

    @property
    def templates(self):
        return [call["json"]["template"]["name"] for call in self.calls]

    def parameters(self, index=-1):
        body = self.calls[index]["json"]["template"]["components"][0]["parameters"]
        return {parameter["parameter_name"]: parameter["text"] for parameter in body}


@pytest.fixture
def cloud_api(monkeypatch):
    fake = FakeCloudAPI()
    monkeypatch.setattr(whatsapp.requests, "post", fake.post)
    return fake
