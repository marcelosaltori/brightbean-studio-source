"""Everyone who uses the site is offered its source code (AGPL-3.0 section 13)."""

import pytest
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.urls import reverse

URL = "https://example.com/source"


@pytest.fixture(autouse=True)
def _url(settings):
    settings.SOURCE_CODE_URL = URL


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["/accounts/login/", "/accounts/signup/"])
def test_visitors_see_the_link(client, path):
    assert f'href="{URL}"' in client.get(path).content.decode()


@pytest.mark.django_db
def test_signed_in_users_see_the_link(client, django_user_model):
    from django.utils import timezone

    user = django_user_model.objects.create_user(
        email="owner@example.com", password="testpass123", tos_accepted_at=timezone.now()
    )
    client.force_login(user)
    response = client.get(reverse("accounts:settings"), follow=True)
    # Once in the sidebar and once in the menu that also opens when it is collapsed.
    assert response.content.decode().count(f'href="{URL}"') == 2


@pytest.mark.parametrize(
    "template",
    [
        "client_portal/magic_link_expired.html",
        "members/invite_expired.html",
        "notifications/unsubscribed.html",
        "oauth2_provider/base.html",
    ],
)
def test_standalone_pages_show_the_link(template):
    assert f'href="{URL}"' in render_to_string(template, request=RequestFactory().get("/"))


def test_no_url_means_no_link(settings):
    settings.SOURCE_CODE_URL = ""
    html = render_to_string("members/invite_expired.html", request=RequestFactory().get("/"))
    assert "Source code" not in html
