import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

pytestmark = pytest.mark.django_db

STALE = {"csrfmiddlewaretoken": "stale"}


@pytest.fixture
def login_url():
    return reverse("admin:login")


@pytest.fixture
def signed_in():
    user = get_user_model().objects.create_user("jeff", password="pw", is_staff=True)
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)
    return client


def test_signed_in_resubmit_redirects_to_post_next(signed_in, login_url):
    response = signed_in.post(login_url, {**STALE, "next": "/trmnl/"})
    assert response.status_code == 302
    assert response.url == "/trmnl/"


def test_signed_in_resubmit_redirects_to_query_next(signed_in, login_url):
    response = signed_in.post(f"{login_url}?next=/trmnl/", STALE)
    assert response.status_code == 302
    assert response.url == "/trmnl/"


def test_offsite_next_falls_back(signed_in, login_url):
    response = signed_in.post(login_url, {**STALE, "next": "https://evil.example/"})
    assert response.status_code == 302
    assert response.url == reverse("admin:index")


def test_no_next_falls_back(signed_in, login_url):
    response = signed_in.post(login_url, STALE)
    assert response.status_code == 302
    assert response.url == reverse("admin:index")


def test_anonymous_bad_token_gets_403(login_url):
    response = Client(enforce_csrf_checks=True).post(login_url, STALE)
    assert response.status_code == 403


def test_signed_in_bad_token_on_other_url_gets_403(signed_in):
    response = signed_in.post("/trmnl/", {**STALE, "next": "/trmnl/"})
    assert response.status_code == 403
