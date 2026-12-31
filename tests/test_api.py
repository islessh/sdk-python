from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from datetime import datetime
from typing import Any, TypeVar

import httpx
import pytest

from isles import AsyncIsles, Isles, IslesError
from isles.types import HttpsPort, RawPort

from .fake import Api, client, sandbox_json

T = TypeVar("T")


def run(work: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(work)


def test_create_by_name_sends_only_given_options():
    api = Api()

    async def go() -> None:
        isles = client(api)
        box = await isles.sandbox("web", size=2, egress={"mode": "deny"})
        assert box.name == "web"
        await isles.sandbox()

    run(go())
    first, second = api.requests
    assert (first.method, first.url.path) == ("PUT", "/v1/sandboxes/web")
    assert first.headers["authorization"] == "Bearer isl_test"
    assert api.body(0) == {"size": 2, "egress": {"mode": "deny"}}
    assert (second.method, second.url.path, second.content) == ("POST", "/v1/sandboxes", b"{}")


def test_names_are_escaped_in_paths():
    api = Api()
    run(client(api).get("a/b"))
    assert api.requests[0].url.raw_path == b"/v1/sandboxes/a%2Fb"


def test_responses_decode_into_types():
    ports = [
        {"port": 80, "kind": "https", "url": "https://web--80.isles.run/"},
        {"port": 53, "kind": "raw", "address": "web.isles.run:14021", "public_port": 14021},
    ]
    api = Api(lambda _: httpx.Response(200, json=sandbox_json(ports=ports)))
    box = run(client(api).get("web"))
    assert isinstance(box.info.ports[0], HttpsPort)
    assert isinstance(box.info.ports[1], RawPort) and box.info.ports[1].public_port == 14021
    assert box.info.environment_outdated is False
    assert box.info.node is not None and box.info.node.token == "node-token"
    assert box.ssh.user == "web"


def test_errors_carry_code_and_status():
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/missing"):
            error = {"code": "not_found", "message": "sandbox missing does not exist"}
            return httpx.Response(404, json={"error": error})
        return httpx.Response(502, text="bad gateway")

    isles = client(Api(answer))
    with pytest.raises(IslesError) as caught:
        run(isles.get("missing"))
    error = caught.value
    assert (error.code, error.status, error.message) == ("not_found", 404, "sandbox missing does not exist")
    with pytest.raises(IslesError) as caught:
        run(isles.get("other"))
    assert (caught.value.code, caught.value.status, str(caught.value)) == ("http_error", 502, "bad gateway")


def test_no_key_and_no_network(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("ISLES_API_KEY", raising=False)
    with pytest.raises(IslesError) as caught:
        run(AsyncIsles().list())
    assert caught.value.code == "unauthorized"

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    isles = AsyncIsles("key", "https://api.test", http_client=httpx.AsyncClient(transport=httpx.MockTransport(refuse)))
    with pytest.raises(IslesError) as caught:
        run(isles.list())
    assert caught.value.code == "unreachable"


def test_credentials_need_https_and_stay_out_of_reprs():
    with pytest.raises(IslesError, match="https"):
        AsyncIsles("isl_test", "http://api.example")
    assert AsyncIsles("isl_test", "http://localhost:8080/").api_url == "http://localhost:8080"
    box = run(client(Api(node_url="http://node.example")).get("web"))
    with pytest.raises(IslesError, match="https"):
        run(box.read("/x"))
    assert "node-token" not in repr(box.info) and "tok/en" not in repr(box.info)


def test_environment_variables_set_the_defaults(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ISLES_API_KEY", "from-env")
    monkeypatch.setenv("ISLES_API_URL", "https://api.example/")
    isles = AsyncIsles()
    assert (isles._api_key, isles.api_url) == ("from-env", "https://api.example")


def test_bodies_leave_out_what_is_not_given():
    answers = {
        "/v1/agents/codex": {
            "name": "codex",
            "title": "Codex",
            "command": "codex",
            "sign_in_command": None,
            "connection": None,
            "model": None,
            "ready": False,
            "accepts": [],
        },
        "/v1/environments/default/env/TOKEN": {
            "name": "TOKEN",
            "kind": "secret",
            "value": None,
            "created_at": "",
            "updated_at": "",
        },
        "/v1/keys": {
            "id": "k",
            "name": "ci",
            "prefix": "isl_",
            "created_at": "",
            "last_used_at": None,
            "permissions": ["sandboxes:read"],
            "sandboxes": None,
            "environments": None,
            "expires_at": None,
            "key": "isl_secret",
        },
        "/v1/environments/staging/diff": {
            "from": 1,
            "to": 2,
            "added": [{"name": "A", "kind": "variable"}],
            "changed": [],
            "removed": [],
        },
    }
    api = Api(lambda request: httpx.Response(200, json=answers[request.url.path]))

    async def go() -> None:
        isles = client(api)
        await isles.agents.set("codex", model=None)
        await isles.agents.use("codex", "chatgpt")
        assert (await isles.env.set("TOKEN", "x", secret=True)).value is None
        created = await isles.create_key("ci", permissions=["sandboxes:read"], expires_at=datetime(2030, 1, 1))
        assert created.key == "isl_secret"
        diff = await isles.environment("staging").diff(1, 2)
        assert (diff.from_, diff.added[0].name) == (1, "A")

    run(go())
    assert api.body(0) == {"model": None}
    assert api.body(1) == {"connection": "chatgpt"}
    assert api.body(2) == {"kind": "secret", "value": "x"}
    assert api.body(3) == {"name": "ci", "permissions": ["sandboxes:read"], "expires_at": "2030-01-01T00:00:00+00:00"}
    assert dict(api.requests[4].url.params) == {"from": "1", "to": "2"}


def test_port_urls():
    api = Api(lambda _: httpx.Response(200, json=sandbox_json(ports=[{"port": 3000, "kind": "https", "url": "u"}])))
    box = run(client(api).get("web"))
    assert box.url(8080) == "https://web--8080.isles.run/"
    assert box.url(8080, with_token=True) == "https://web--8080.isles.run/?isles_token=tok%2Fen"
    assert box.url(3000, with_token=True) == "https://web--3000.isles.run/"
    with pytest.raises(IslesError):
        box.url(0)


def test_files_go_to_the_node_and_retry_after_401():
    api = Api(node_url="https://web.isles.run")
    refused: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/files" and not refused:
            refused.append(request)
            return httpx.Response(401, text="this sandbox is not on this node")
        return api(request)

    async def go() -> None:
        http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
        isles = AsyncIsles("key", "https://api.test", http_client=http)
        box = await isles.get("web")
        await box.write("/work/a b.txt", "héllo", mode=0o600)
        assert await box.read_text("/work/a b.txt") == "héllo"
        with pytest.raises(IslesError) as caught:
            await box.read("/missing")
        assert caught.value.code == "not_found"

    run(go())
    put = next(request for request in api.requests if request.method == "PUT")
    assert put.url.host == "web.isles.run"
    assert put.headers["authorization"] == "Bearer node-token"
    assert dict(put.url.params) == {"path": "/work/a b.txt", "mode": "600"}
    # The 401 asked the API for the sandbox again before the retry.
    assert [request.url.path for request in api.requests][:3] == ["/v1/sandboxes/web", "/v1/sandboxes/web", "/v1/files"]


def test_sync_client_runs_the_same_calls():
    api = Api()
    isles = Isles("key", "https://api.test")
    isles._inner._client = httpx.AsyncClient(transport=httpx.MockTransport(api))
    with isles:
        box = isles.sandbox("web")
        assert box.state == "running"
        assert box.refresh().name == "web"
    assert [request.method for request in api.requests] == ["PUT", "GET"]


def test_resize_stopped_keeps_identity_and_hold():
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/sandboxes/web"
        size = 2 if request.method == "PATCH" else 1
        hold = {"id": "hold", "reason": "flood", "review_required": False}
        return httpx.Response(200, json=sandbox_json(state="stopped", size=size, revision=size, abuse_hold=hold))

    api = Api(respond)
    with Isles("key", "https://api.test") as isles:
        isles._inner._client = httpx.AsyncClient(transport=httpx.MockTransport(api))
        box = isles.get("web")
        assert box.resize(2) is box
        assert box.state == "stopped" and box.info.size == 2
        assert box.info.abuse_hold and box.info.abuse_hold.reason == "flood"
        with pytest.raises(IslesError, match="Expected size"):
            box.resize(3)  # type: ignore[arg-type]
    assert [r.method for r in api.requests] == ["GET", "PATCH"]
    assert api.body() == {"size": 2, "restart": False}


def test_async_resize_requires_restart_and_waits_for_boot():
    def respond(request: httpx.Request) -> httpx.Response:
        if len(api.requests) == 1:
            return httpx.Response(200, json=sandbox_json(state="sleeping"))
        if request.method == "GET":
            return httpx.Response(200, json=sandbox_json(revision=3, size=4))
        if not api.body()["restart"]:
            return httpx.Response(409, json={"error": {"code": "wrong_state", "message": "stop first"}})
        return httpx.Response(200, json=sandbox_json(state="stopped", operation="start", revision=2, size=4))

    api = Api(respond)

    async def go() -> None:
        box = await client(api).get("web")
        with pytest.raises(IslesError, match="stop first"):
            await box.resize(4)
        assert box.info.size == 1
        assert await box.resize(4, restart=True) is box
        assert box.state == "running" and box.info.size == 4

    run(go())
    assert [r.method for r in api.requests] == ["GET", "PATCH", "PATCH", "GET"]
    assert api.body(2) == {"size": 4, "restart": True}


def test_cursor_paging_and_typed_lifecycle():
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("after") == "a":
            return httpx.Response(200, json={"sandboxes": [sandbox_json("b", state="sleeping")]})
        first = sandbox_json("a", operation="move", operation_id="transfer")
        return httpx.Response(200, json={"sandboxes": [first], "next": "a"})

    api = Api(respond)
    first, second = run(client(api).list())
    assert first.operation == "move"
    assert first.info.operation_id == "transfer"
    assert second.name == "b" and second.state == "sleeping" and second.health == "healthy"
    assert len(api.requests) == 2


def test_request_diagnostics_from_generated_client():
    def respond(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {"code": "rate_limited", "request_id": "log1", "retry_after": 4}})

    with pytest.raises(IslesError) as error:
        run(client(Api(respond)).api.get_sandbox(name="project"))
    assert error.value.request_id == "log1"
    assert error.value.retry_after == 4


def test_mcp_agent_selection_is_scoped_to_an_environment():
    api = Api(lambda _: httpx.Response(404, json={"error": {"code": "not_found", "message": "missing"}}))
    connections = client(api).connections
    for selection in (["codex"], None, []):
        with pytest.raises(IslesError, match="missing"):
            run(connections.attach("tools", "lab", mcp_agents=selection))
    assert all(r.url.path == "/v1/environments/lab/connections/tools" for r in api.requests)
    assert api.body(0) == {"mcp_agents": ["codex"]}
    assert not api.requests[1].content
    assert api.body(2) == {"mcp_agents": []}
