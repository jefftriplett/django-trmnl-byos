"""The MCP server at /mcp: who may connect, and what the TRMNL tools do."""

import datetime as dt
import json
import typing

import pytest
from django.test import Client as DjangoClient
from django.test import RequestFactory
from django.urls import resolve
from django_mcpz.oauth.models import AccessToken, Client

from django_trmnl_byos import mcp_tools
from django_trmnl_byos.models import PluginInstance
from django_trmnl_byos.services import MERGE_STRATEGIES

from .conftest import fake_render

pytestmark = pytest.mark.django_db

PROTOCOL_VERSION = "2026-07-28"
TOKEN = "sekret"
TOOLS = {
    "list_devices",
    "list_dashboards",
    "list_playlists",
    "list_plugin_instances",
    "get_plugin_instance",
    "update_plugin_data",
    "queue_render",
}


WRITE_TOOLS = {"update_plugin_data", "queue_render"}


@pytest.fixture(autouse=True)
def shared_token(settings):
    settings.MCP_AUTH_TOKEN = TOKEN
    settings.MCP_ENABLE_WRITES = True


@pytest.fixture
def queued(monkeypatch):
    """Record enqueue_render calls instead of queueing django-q2 tasks."""
    calls = []
    monkeypatch.setattr("django_trmnl_byos.tasks.enqueue_render", lambda ids: calls.append(sorted(set(ids))))
    monkeypatch.setattr(mcp_tools, "enqueue_render", lambda ids: calls.append(sorted(set(ids))))
    return calls


def mcp_post(client, method, params=None, *, token=TOKEN, path="/mcp"):
    params = dict(params or {})
    params["_meta"] = {
        "io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION,
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    headers = {"MCP-Protocol-Version": PROTOCOL_VERSION, "Mcp-Method": method}
    if "name" in params:
        headers["Mcp-Name"] = params["name"]
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return client.post(
        path,
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}),
        content_type="application/json",
        headers=headers,
    )


def call(client, name, arguments=None):
    response = mcp_post(client, "tools/call", {"name": name, "arguments": arguments or {}})
    assert response.status_code == 200, response.content
    result = response.json()["result"]
    assert result["isError"] is False, result
    return result["structuredContent"]


def call_error(client, name, arguments=None):
    result = mcp_post(client, "tools/call", {"name": name, "arguments": arguments or {}}).json()["result"]
    assert result["isError"] is True, result
    return result["content"][0]["text"]


def oauth_token(user):
    client = Client.objects.create(client_id="test", kind=Client.Kind.REGISTERED)
    _, value = AccessToken.create(
        lifetime=dt.timedelta(hours=1), client=client, user=user, resource="http://testserver/mcp"
    )
    return value


# --- routing and auth ------------------------------------------------------------


def test_served_at_mcp_without_a_trailing_slash(client):
    assert resolve("/mcp").url_name == "mcp"
    response = mcp_post(client, "tools/list")
    assert response.status_code == 200
    assert {tool["name"] for tool in response.json()["result"]["tools"]} == TOOLS


def test_the_trailing_slash_is_an_alias_of_mcp(client):
    assert resolve("/mcp/").url_name == "mcp-slash"
    response = mcp_post(client, "tools/list", path="/mcp/")
    assert response.status_code == 200
    assert {tool["name"] for tool in response.json()["result"]["tools"]} == TOOLS


def test_the_trailing_slash_is_not_csrf_checked():
    client = DjangoClient(enforce_csrf_checks=True)
    assert mcp_post(client, "tools/list", path="/mcp/").status_code == 200


def test_the_slash_gives_the_same_challenge_as_no_slash(client):
    plain = mcp_post(client, "tools/list", token=None, path="/mcp")
    slash = mcp_post(client, "tools/list", token=None, path="/mcp/")
    assert slash.status_code == plain.status_code == 401
    assert slash["WWW-Authenticate"] == plain["WWW-Authenticate"]
    assert 'resource_metadata="http://testserver/.well-known/oauth-protected-resource/mcp"' in slash["WWW-Authenticate"]


@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
def test_an_oauth_token_works_on_both_urls(client, settings, django_user_model, path):
    settings.MCP_AUTH_TOKEN = ""
    staff = django_user_model.objects.create_user(username="staff", password="pw", is_staff=True)
    assert mcp_post(client, "tools/list", token=oauth_token(staff), path=path).status_code == 200


@pytest.mark.parametrize("token", [None, "", "wrong"])
def test_bad_credentials_get_the_oauth_challenge(client, token):
    response = mcp_post(client, "tools/list", token=token)
    assert response.status_code == 401
    assert (
        'resource_metadata="http://testserver/.well-known/oauth-protected-resource/mcp"' in response["WWW-Authenticate"]
    )


def test_an_empty_token_setting_does_not_open_the_endpoint(client, settings):
    settings.MCP_AUTH_TOKEN = ""
    assert mcp_post(client, "tools/list", token=None).status_code == 401
    assert mcp_post(client, "tools/list", token="").status_code == 401


def test_discovery_documents(client):
    resource = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert resource["resource"] == "http://testserver/mcp"
    assert resource["authorization_servers"] == ["http://testserver/oauth"]
    assert client.get("/.well-known/oauth-authorization-server/oauth").status_code == 200


def test_staff_connect_through_oauth_without_a_shared_token(client, settings, django_user_model):
    settings.MCP_AUTH_TOKEN = ""
    staff = django_user_model.objects.create_user(username="staff", password="pw", is_staff=True)
    assert mcp_post(client, "tools/list", token=oauth_token(staff)).status_code == 200


def test_non_staff_oauth_users_are_turned_away(client, django_user_model):
    member = django_user_model.objects.create_user(username="member", password="pw")
    assert mcp_post(client, "tools/list", token=oauth_token(member)).status_code == 403


def test_tool_annotations(client):
    tools = {tool["name"]: tool for tool in mcp_post(client, "tools/list").json()["result"]["tools"]}
    for name in ("list_devices", "list_dashboards", "list_playlists", "list_plugin_instances", "get_plugin_instance"):
        assert tools[name]["annotations"] == {"readOnlyHint": True}, name
    assert tools["update_plugin_data"]["annotations"]["destructiveHint"] is True


# --- write gate ----------------------------------------------------------------------


def tool_names(client):
    return {tool["name"] for tool in mcp_post(client, "tools/list").json()["result"]["tools"]}


@pytest.mark.parametrize(
    ("enable_writes", "auth_token"),
    [(False, TOKEN), (False, ""), (True, "")],
    ids=["writes-off", "writes-off-no-token", "writes-on-no-token"],
)
def test_write_tools_are_hidden_and_refuse_calls_unless_both_settings_are_set(
    client, settings, django_user_model, single, queued, enable_writes, auth_token
):
    settings.MCP_ENABLE_WRITES = enable_writes
    settings.MCP_AUTH_TOKEN = auth_token
    # With no shared token, a staff OAuth token is the way in.
    staff = django_user_model.objects.create_user(username="staff", password="pw", is_staff=True)
    token = oauth_token(staff)

    def post(method, params=None):
        return mcp_post(client, method, params, token=token)

    listed = {tool["name"] for tool in post("tools/list").json()["result"]["tools"]}
    assert listed == TOOLS - WRITE_TOOLS

    attempts = {
        "update_plugin_data": {"instance": "Note", "merge_variables": {"a": 1}},
        "queue_render": {"dashboard_id": single.pk},
    }
    for name, arguments in attempts.items():
        response = post("tools/call", {"name": name, "arguments": arguments})
        assert response.json()["error"]["message"] == f"Unknown tool: {name!r}", name
    assert queued == []


def test_a_project_with_writes_on_and_no_token_still_starts(settings):
    """No startup check: the write tools just stay off."""
    from django.core.checks import run_checks

    from config import mcp as project_mcp

    settings.MCP_ENABLE_WRITES = True
    settings.MCP_AUTH_TOKEN = ""
    assert project_mcp.writes_enabled() is False
    assert not [message for message in run_checks() if "MCP" in message.msg]


def test_read_tools_work_while_writes_are_off(client, settings, single):
    settings.MCP_ENABLE_WRITES = False
    assert call(client, "list_dashboards")["dashboards"][0]["name"] == single.name


def test_write_tools_are_listed_when_both_settings_are_set(client):
    assert tool_names(client) == TOOLS


def test_instructions_only_promise_the_write_tools_when_they_are_on():
    from config.mcp import server_instructions

    on, off = server_instructions(True), server_instructions(False)
    assert all(name in on for name in WRITE_TOOLS)
    assert not any(name in off for name in WRITE_TOOLS)
    assert "read-only" in off


def test_register_tools_without_a_permission_registers_the_write_tools(client, django_user_model):
    from django_mcpz.server import MCPServer

    server = MCPServer(name="other", version="1", auth=lambda request: None)
    mcp_tools.register_tools(server)
    request = RequestFactory().post("/mcp")
    names = {tool.name for tool in server._tools.values() if tool.permitted(request)}
    assert WRITE_TOOLS <= names


def test_register_tools_passes_write_permission_to_the_write_tools_only():
    from django_mcpz.server import MCPServer

    server = MCPServer(name="other", version="1", auth=lambda request: None)
    mcp_tools.register_tools(server, write_permission=lambda request: False)
    request = RequestFactory().post("/mcp")
    names = {tool.name for tool in server._tools.values() if tool.permitted(request)}
    assert names == TOOLS - WRITE_TOOLS


def test_merge_strategy_enum_matches_the_service():
    assert set(typing.get_args(mcp_tools.MergeStrategy)) == set(MERGE_STRATEGIES)


# --- tools -------------------------------------------------------------------------


def test_list_devices_reports_telemetry_and_the_current_render(client, device, single):
    render = fake_render(single)
    device.last_render = render
    device.battery_voltage = 4.1
    device.save()

    [row] = call(client, "list_devices")["devices"]
    assert row["playlist"] == "Main"
    assert row["telemetry"]["battery_voltage"] == 4.1
    assert row["current_render"]["dashboard"] == "Single"
    assert row["current_render"]["image_url"] == f"http://testserver/api/images/{render.pk}.{render.extension}"


def test_list_dashboards_shows_cells_and_renders(client, device, single, fluid):
    fake_render(single)
    dashboards = {row["name"]: row for row in call(client, "list_dashboards")["dashboards"]}
    assert [cell["instance"] for cell in dashboards["Fluid"]["cells"]] == ["Note", "Clock"]
    [target] = dashboards["Single"]["renders"]
    assert (target["profile"], target["orientation"]) == ("og", "landscape")
    assert target["latest"]["dashboard"] == "Single"
    assert dashboards["Fluid"]["renders"][0]["latest"] is None


def test_list_playlists(client, device):
    [playlist] = call(client, "list_playlists")["playlists"]
    assert playlist["devices"] == ["TRMNL"]
    assert [item["dashboard"] for item in playlist["items"]] == ["Single", "Fluid"]
    assert playlist["items"][1]["refresh_rate"] == 300


def test_list_and_get_plugin_instances(client, single):
    instances = {row["name"]: row for row in call(client, "list_plugin_instances")["plugin_instances"]}
    assert instances["Note"]["dashboards"] == ["Single"]

    by_name = call(client, "get_plugin_instance", {"instance": "Note"})
    by_uuid = call(client, "get_plugin_instance", {"instance": instances["Note"]["uuid"]})
    assert by_name == by_uuid
    assert by_name["settings"]["title"] == "Hi"


def test_unknown_instance_is_a_tool_error(client):
    assert "list_plugin_instances" in call_error(client, "get_plugin_instance", {"instance": "nope"})


def test_update_plugin_data_merges_like_the_webhook_and_queues_renders(client, single, queued):
    instance = PluginInstance.objects.create(
        name="Hook", plugin="markup", merge_variables={"sensor": {"humidity": 40}, "temps": [1, 2]}
    )
    single.cells.create(instance=instance, position=1)

    result = call(
        client,
        "update_plugin_data",
        {"instance": "Hook", "merge_variables": {"sensor": {"temperature": 42}}, "merge_strategy": "deep_merge"},
    )
    assert result["merge_variables"] == {"sensor": {"humidity": 40, "temperature": 42}, "temps": [1, 2]}
    assert result["queued_dashboards"] == [single.pk]
    assert queued == [[single.pk]]

    call(
        client,
        "update_plugin_data",
        {"instance": "Hook", "merge_variables": {"temps": [3, 4]}, "merge_strategy": "stream", "stream_limit": 3},
    )
    instance.refresh_from_db()
    assert instance.merge_variables["temps"] == [2, 3, 4]


def test_update_plugin_data_enforces_the_size_limit(client, settings, message, queued):
    settings.DJANGO_TRMNL_BYOS = {**getattr(settings, "DJANGO_TRMNL_BYOS", {}), "WEBHOOK_MAX_BYTES": 50}
    message_text = call_error(
        client, "update_plugin_data", {"instance": "Note", "merge_variables": {"text": "x" * 100}}
    )
    assert message_text == "Merged payload too large"
    assert queued == []


def test_update_plugin_data_rejects_unknown_strategies(client, message):
    text = call_error(
        client, "update_plugin_data", {"instance": "Note", "merge_variables": {}, "merge_strategy": "explode"}
    )
    assert "Invalid arguments" in text


def test_queue_render(client, device, single, queued):
    result = call(client, "queue_render", {"dashboard_id": single.pk})
    assert result["queued"] is True
    assert result["targets"] == [{"profile": "og", "orientation": "landscape"}]
    assert queued == [[single.pk]]


def test_queue_render_for_a_dashboard_no_device_shows(client, single, queued):
    result = call(client, "queue_render", {"dashboard_id": single.pk})
    assert result["queued"] is False
    assert result["note"]


def test_queue_render_unknown_dashboard(client):
    assert "list_dashboards" in call_error(client, "queue_render", {"dashboard_id": 999})
