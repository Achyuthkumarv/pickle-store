import pytest
from django.core.cache import cache

from core.utils import client_ip, over_limit


@pytest.fixture(autouse=True)
def _empty_cache():
    cache.clear()
    yield
    cache.clear()


def test_without_proxies_the_address_is_remote_addr(rf, settings):
    settings.NUM_PROXIES = 0
    request = rf.get("/", REMOTE_ADDR="203.0.113.5", HTTP_X_FORWARDED_FOR="1.2.3.4")

    assert client_ip(request) == "203.0.113.5"  # X-Forwarded-For is ignored: anyone can send it


@pytest.mark.parametrize(
    "proxies, forwarded, expected",
    [
        (1, "203.0.113.5", "203.0.113.5"),
        (1, "1.2.3.4, 203.0.113.5", "203.0.113.5"),  # the entry nginx added, not the made-up one
        (2, "1.2.3.4, 203.0.113.5, 10.0.0.2", "203.0.113.5"),
        (1, "2001:db8::1", "2001:db8::1"),
        (1, "", "10.0.0.1"),  # no header: the proxy's own address
        (2, "203.0.113.5", "10.0.0.1"),  # fewer hops than proxies
        (1, "not-an-ip", "10.0.0.1"),
    ],
)
def test_behind_proxies_the_nth_address_from_the_right(rf, settings, proxies, forwarded, expected):
    settings.NUM_PROXIES = proxies
    request = rf.get("/", REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR=forwarded)

    assert client_ip(request) == expected


def test_over_limit_counts_per_visitor(rf, settings):
    settings.NUM_PROXIES = 0
    one = rf.post("/", REMOTE_ADDR="203.0.113.5")
    other = rf.post("/", REMOTE_ADDR="198.51.100.9")

    assert [over_limit("test", one, 3, 60) for _ in range(4)] == [False, False, False, True]
    assert over_limit("test", other, 3, 60) is False
    assert over_limit("another-scope", one, 3, 60) is False
