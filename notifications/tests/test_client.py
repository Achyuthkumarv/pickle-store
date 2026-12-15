"""notifications.whatsapp: the one request the store makes to Meta's Cloud API."""

import pytest
import requests

from notifications import whatsapp

from .conftest import NUMBER_ID


def send(**parameters):
    return whatsapp.send_template(
        "919876543210", "order_shipped", "en", parameters or {"customer_name": "Asha"}
    )


def test_a_template_message_is_sent_with_named_parameters(connected, cloud_api):
    wamid = send(customer_name="Asha", order_number="PKL-00007")

    assert wamid == "wamid.TEST0001"
    [call] = cloud_api.calls
    assert call["url"] == f"https://graph.facebook.com/v25.0/{NUMBER_ID}/messages"
    assert call["headers"] == {"Authorization": "Bearer test-access-token"}
    assert call["timeout"] == whatsapp.TIMEOUT
    assert call["json"] == {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": "919876543210",
        "type": "template",
        "template": {
            "name": "order_shipped",
            "language": {"code": "en"},
            "components": [
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "parameter_name": "customer_name", "text": "Asha"},
                        {"type": "text", "parameter_name": "order_number", "text": "PKL-00007"},
                    ],
                }
            ],
        },
    }


def test_parameter_values_are_kept_on_one_line(connected, cloud_api):
    send(customer_name="Asha\n\tRao    Kumar")

    assert cloud_api.parameters() == {"customer_name": "Asha Rao Kumar"}


def test_a_permanent_error_says_what_meta_said(connected, cloud_api):
    cloud_api.fail(132001, "Template name does not exist in the translation", "order_shipped (en)")

    with pytest.raises(whatsapp.WhatsAppError) as error:
        send()

    assert error.value.code == 132001 and not error.value.retryable
    assert str(error.value) == (
        "Template name does not exist in the translation order_shipped (en)"
    )


@pytest.mark.parametrize("code", [130429, 131000, 131056, 190])
def test_temporary_errors_are_retried_later(connected, cloud_api, code):
    cloud_api.fail(code)

    with pytest.raises(whatsapp.WhatsAppError) as error:
        send()

    assert error.value.retryable


def test_a_server_error_without_details_is_retried(connected, cloud_api):
    cloud_api.reply(503, {})

    with pytest.raises(whatsapp.WhatsAppError) as error:
        send()

    assert error.value.retryable and str(error.value) == "WhatsApp answered HTTP 503."


def test_a_network_problem_is_retried(connected, cloud_api):
    cloud_api.reply(raises=requests.ConnectionError("down"))

    with pytest.raises(whatsapp.WhatsAppError) as error:
        send()

    assert error.value.retryable and "ConnectionError" in str(error.value)


def test_nothing_is_sent_without_the_servers_whatsapp_details(settings, cloud_api):
    settings.WHATSAPP_ACCESS_TOKEN = ""

    assert not whatsapp.is_configured()
    with pytest.raises(whatsapp.WhatsAppError) as error:
        send()

    assert not error.value.retryable and cloud_api.calls == []
