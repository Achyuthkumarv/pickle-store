from django.contrib.messages import constants
from django.contrib.messages.storage.base import Message

from core.templatetags.flash import has_message_tag, message_target


def test_has_message_tag_matches_whole_tags_only():
    message = Message(constants.SUCCESS, "Added", extra_tags="view-cart at-product-12")

    assert has_message_tag(message, "view-cart")
    assert not has_message_tag(message, "view")
    assert not has_message_tag(Message(constants.INFO, "Hello"), "view-cart")


def test_message_target():
    assert message_target(Message(constants.SUCCESS, "x", extra_tags="view-cart at-line-7")) == (
        "line-7"
    )
    assert message_target(Message(constants.SUCCESS, "x", extra_tags="at-")) == ""
    assert message_target(Message(constants.SUCCESS, "x")) == ""
