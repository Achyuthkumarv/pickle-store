import pytest
from django.http import HttpResponse

from core.middleware import SiteConfigMiddleware
from core.models import SiteConfig

pytestmark = pytest.mark.django_db


def test_site_config_is_read_lazily_and_once_per_request(rf, django_assert_num_queries):
    expected = SiteConfig.get().store_name
    request = rf.get("/")
    middleware = SiteConfigMiddleware(lambda request: HttpResponse())

    with django_assert_num_queries(0):
        middleware(request)  # nothing is read yet
    with django_assert_num_queries(1):
        assert request.site_config.pk == 1
        assert request.site_config.store_name == expected
