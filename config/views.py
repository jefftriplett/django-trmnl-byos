from django.apps import apps
from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import redirect, resolve_url
from django.urls import NoReverseMatch, reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.csrf import csrf_failure as default_csrf_failure
from django.views.generic.base import View

from django_trmnl_byos import __version__


class VersionView(View):
    """Plain-text version at /version.txt, which the workspace's `just check-versions` reads."""

    def get(self, request):
        return HttpResponse(__version__, content_type="text/plain")


def login_paths():
    """The paths of every login form this project serves."""
    paths = {resolve_url(settings.LOGIN_URL)}
    names = ["admin:login"] if apps.is_installed("django.contrib.admin") else []
    if apps.is_installed("allauth"):
        names.append("account_login")
    for name in names:
        try:
            paths.add(reverse(name))
        except NoReverseMatch:
            continue
    return paths


def csrf_failure(request, reason=""):
    """Send an already signed-in user away from a re-submitted login form.

    A password manager's autofill and Enter can submit the login form twice. The first
    POST signs the user in and rotates the CSRF token, so the second carries a stale
    token and would get a 403 instead of the redirect. Every other CSRF failure keeps
    Django's default 403.
    """
    if request.method == "POST" and request.user.is_authenticated and request.path in login_paths():
        next_url = request.POST.get("next") or request.GET.get("next") or ""
        if next_url and url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            return redirect(next_url)
        return redirect(settings.LOGIN_REDIRECT_URL)
    return default_csrf_failure(request, reason=reason)
