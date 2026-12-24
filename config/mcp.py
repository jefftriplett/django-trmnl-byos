"""MCP server for this project, built on django-mcpz, routed at ``/mcp``
(``/mcp/`` is an alias, see ``server_with_slash``).

The tools live in the reusable app (``django_trmnl_byos.mcp_tools``); this module
owns the server and who may use it. Every request needs a credential - there is
no open mode:

- the shared ``MCP_AUTH_TOKEN``, sent as ``Authorization: Bearer <token>``, for
  scripts and developer tools that send a pasted credential;
- an OAuth access token from ``django_mcpz.oauth`` held by a staff account, for
  clients that sign the user in through ``/oauth/authorize`` (Claude Code,
  Claude.ai, ChatGPT).

An empty ``MCP_AUTH_TOKEN`` turns the shared token off; it never opens the endpoint.

The write tools (``update_plugin_data`` and ``queue_render``) are off by default. They need
both ``MCP_ENABLE_WRITES`` and ``MCP_AUTH_TOKEN``; with either missing they are hidden from
``tools/list`` and refuse a direct call, and the project still starts.
"""

import secrets
from http import HTTPStatus

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django_mcpz.oauth.auth import oauth_auth
from django_mcpz.server import MCPServer

from django_trmnl_byos import __version__
from django_trmnl_byos.mcp_tools import register_tools


def mcp_auth(request: HttpRequest) -> HttpResponse | None:
    """Accept the shared ``MCP_AUTH_TOKEN``, or an OAuth access token held by staff."""
    token = settings.MCP_AUTH_TOKEN
    if token:
        presented = request.headers.get("Authorization", "")
        # Compare as bytes: secrets.compare_digest raises TypeError on non-ASCII str.
        if secrets.compare_digest(presented.encode(), f"Bearer {token}".encode()):
            return None

    challenge = oauth_auth(request)
    if challenge is not None:
        # The challenge's resource_metadata is how clients find the authorization
        # server, so every 401 carries it.
        response = JsonResponse({"error": "unauthorized"}, status=HTTPStatus.UNAUTHORIZED)
        response.headers["WWW-Authenticate"] = challenge.headers["WWW-Authenticate"]
        return response
    if not request.user.is_staff:
        return JsonResponse(
            {"error": "forbidden", "detail": "Only staff accounts may connect."},
            status=HTTPStatus.FORBIDDEN,
        )
    return None


def writes_enabled(request: HttpRequest | None = None) -> bool:
    """Whether the write tools are on: ``MCP_ENABLE_WRITES`` and a shared ``MCP_AUTH_TOKEN``."""
    return settings.MCP_ENABLE_WRITES and bool(settings.MCP_AUTH_TOKEN)


def server_instructions(writes: bool) -> str:
    """The instructions sent to clients, which only mention the write tools when they are on."""
    reads = (
        "list_devices shows each device's telemetry and the render it is showing; list_dashboards "
        "and list_playlists show what devices display; list_plugin_instances and get_plugin_instance "
        "show each plugin's settings and data. "
    )
    if not writes:
        return "Read a TRMNL e-ink setup. " + reads + "This server is read-only: it cannot change plugin data."
    return (
        "Read and manage a TRMNL e-ink setup. "
        + reads
        + "To change what a dashboard shows, call update_plugin_data on the plugin instance (the same "
        "as posting to its webhook); that queues a re-render. queue_render re-renders a dashboard on "
        "demand. Renders run on a background worker, so check list_dashboards for the new image."
    )


server = MCPServer(
    name="django-trmnl-byos",
    title="TRMNL",
    version=__version__,
    # Read when this module loads, so it follows the settings the process started with.
    instructions=server_instructions(writes_enabled()),
    auth=mcp_auth,
)
register_tools(server, write_permission=writes_enabled)


@csrf_exempt
def server_with_slash(request: HttpRequest) -> HttpResponse:
    """Serve ``/mcp/`` as an alias of ``/mcp``.

    Some clients are configured with the trailing slash, and a POST can't follow a
    redirect. The path is rewritten to the slashless form before calling ``server``,
    so the resource URL that OAuth tokens are bound to, and the ``resource_metadata``
    in the 401 challenge, match ``/mcp``. ``csrf_exempt`` matches the server itself:
    the credential is the guard.
    """
    request.path = request.path.removesuffix("/")
    request.path_info = request.path_info.removesuffix("/")
    request.META["PATH_INFO"] = request.path_info
    return server(request)
