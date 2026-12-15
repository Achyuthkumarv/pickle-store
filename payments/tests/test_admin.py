import pytest

from payments.models import WebhookEvent

pytestmark = pytest.mark.django_db

LIST = "/manage/payments/webhookevent/"


@pytest.fixture
def events():
    first = WebhookEvent.objects.create(
        event_id="evt_Test0000000001",
        event_type="payment.captured",
        payload={"event": "payment.captured", "payload": {"payment": {"entity": {"id": "pay_1"}}}},
        processed=True,
    )
    second = WebhookEvent.objects.create(
        event_id="evt_Test0000000002",
        event_type="refund.processed",
        payload={"event": "refund.processed", "note": "<script>alert(1)</script>"},
        processed=False,
        error="RuntimeError: database went away",
    )
    return first, second


def test_webhook_events_are_listed_with_filters(admin_client, events):
    response = admin_client.get(LIST)

    assert response.status_code == 200
    content = response.content.decode()
    assert "evt_Test0000000001" in content and "evt_Test0000000002" in content
    changelist = response.context["cl"]
    assert list(changelist.list_display) == [
        "short_event_id",
        "event_type",
        "processed",
        "received_at",
    ]
    assert [f.title for f in changelist.filter_specs] == ["event type", "processed"]
    filtered = admin_client.get(LIST, {"processed__exact": "0"}).content.decode()
    assert "evt_Test0000000002" in filtered and "evt_Test0000000001" not in filtered


def test_webhook_events_are_read_only(admin_client, events):
    first, _ = events

    assert admin_client.get(f"{LIST}add/").status_code == 403
    assert admin_client.post(f"{LIST}{first.pk}/delete/").status_code == 403
    view = admin_client.get(f"{LIST}{first.pk}/change/")
    assert view.status_code == 200
    assert view.context["has_change_permission"] is False
    content = view.content.decode()
    assert 'name="_save"' not in content
    assert admin_client.post(f"{LIST}{first.pk}/change/", {"event_type": "x"}).status_code == 403
    first.refresh_from_db()
    assert first.event_type == "payment.captured"
    assert "action-checkbox" not in admin_client.get(LIST).content.decode()  # no bulk delete


def test_the_payload_is_pretty_printed_and_escaped(admin_client, events):
    _, second = events

    content = admin_client.get(f"{LIST}{second.pk}/change/").content.decode()

    assert "<pre " in content
    assert "&quot;event&quot;: &quot;refund.processed&quot;" in content
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in content
    assert "<script>alert(1)</script>" not in content
    assert "RuntimeError: database went away" in content


def test_long_event_ids_are_shortened_in_the_list_only(admin_client):
    body_hash = "a" * 64  # the fallback id when X-Razorpay-Event-Id is missing
    event = WebhookEvent.objects.create(
        event_id=body_hash, event_type="payment.captured", payload={}, processed=True
    )

    listed = admin_client.get(LIST).content.decode()
    detail = admin_client.get(f"{LIST}{event.pk}/change/").content.decode()

    assert f"{'a' * 20}…" in listed and body_hash not in listed
    assert body_hash in detail
