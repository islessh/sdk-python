from __future__ import annotations

import builtins
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote, urlsplit

import httpx

from ._decode import load
from ._errors import IslesError
from .types import (
    Agent,
    AgentModels,
    Connection,
    ConnectionPreset,
    DesktopAction,
    EnvEntry,
    EnvInput,
    EnvironmentDiff,
    EnvironmentInfo,
    EnvironmentVersion,
    GitHubInstall,
    Repository,
    SignIn,
    SignInKind,
)

if TYPE_CHECKING:
    from ._client import AsyncIsles


class Omit:
    """The default of an argument that is left out of the request, where None has a meaning of its own."""

    def __repr__(self) -> str:
        return "OMIT"


OMIT = Omit()


def path_part(value: str) -> str:
    if value in ("", ".", ".."):
        raise IslesError("invalid", "invalid URL path component")
    return quote(value, safe="")


def require_https(url: str, what: str) -> str:
    """Return the URL if credentials sent to it are encrypted. Plain HTTP passes only for this computer."""
    parts = urlsplit(url)
    local = parts.hostname in ("localhost", "127.0.0.1", "::1")
    if (
        parts.hostname
        and not parts.username
        and not parts.password
        and not parts.query
        and not parts.fragment
        and parts.path in ("", "/")
        and (parts.scheme == "https" or (parts.scheme == "http" and local))
    ):
        return url.rstrip("/")
    raise IslesError("invalid", f"{what} requires an https origin or localhost")


def given(**fields: Any) -> dict[str, Any]:
    return {key: value for key, value in fields.items() if value is not OMIT}


def present(fields: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in fields.items() if value is not None}


class AsyncEnv:
    """Variables and secrets that sandboxes get as environment variables.

    `client.env` has those of the `default` environment, which sandboxes use unless you name another one.
    `client.environment("staging").env` has those of `staging`. `box.env` has those you set on one sandbox,
    which replace any with the same name from its environment. A sandbox gets changes at its next start.
    """

    def __init__(self, client: AsyncIsles, path: Callable[[], str]) -> None:
        self._client = client
        self._path = path

    async def replace(self, entries: list[EnvInput]) -> list[EnvEntry]:
        """Replace all variables and secrets with `entries`. Any that are not in the list are deleted. A
        secret without a `value` keeps its current one.
        """
        body = {"env": [dict(entry) for entry in entries]}
        return load(list[EnvEntry], (await self._client._request("PUT", self._path(), body))["env"])

    async def set(self, name: str, value: str, *, secret: bool = False) -> EnvEntry:
        """Create or change a variable, or a secret if `secret=True`. The API never returns the value of a secret."""
        body = {"kind": "secret" if secret else "variable", "value": value}
        return load(EnvEntry, await self._client._request("PUT", f"{self._path()}/{path_part(name)}", body))

    async def unset(self, name: str) -> None:
        """Delete a variable or secret. Succeeds if it does not exist."""
        await self._client._request("DELETE", f"{self._path()}/{path_part(name)}")

    async def list(self) -> builtins.list[EnvEntry]:
        """List the variables and secrets, sorted by name. The `value` of a secret is None."""
        return load(list[EnvEntry], (await self._client._request("GET", self._path()))["env"])


class AsyncEnvironment:
    """A named set of variables and secrets that sandboxes share. Get one with `client.environment(name)`.

    `env` changes its variables and secrets. Each change creates a new version. To create a sandbox in it,
    pass its name as `environment` to `client.sandbox()`.
    """

    def __init__(self, client: AsyncIsles, name: str) -> None:
        self.name = name
        self._client = client
        self._path = f"/v1/environments/{path_part(name)}"
        self.env = AsyncEnv(client, lambda: f"{self._path}/env")

    async def info(self) -> EnvironmentInfo:
        """Get the environment's details, such as its description and latest version. Raises `not_found` if it
        does not exist.
        """
        return load(EnvironmentInfo, await self._client._request("GET", self._path))

    async def create(self, *, description: str | None = None, copy_from: str | None = None) -> EnvironmentInfo:
        """Create the environment if it does not exist, and set its description if you pass one. Safe to call
        again.

        With `copy_from`, the new environment starts with everything that one has: variables, secrets,
        connections, agents and GitHub repositories. It then raises `name_taken` if the environment already
        exists.
        """
        body = present({"description": description, "copy_from": copy_from})
        return load(EnvironmentInfo, await self._client._request("PUT", self._path, body))

    async def rename(self, name: str) -> AsyncEnvironment:
        """Rename the environment, and return it under its new name. This object keeps the old name.

        Its sandboxes, snapshots and the API keys limited to it stay with it.
        """
        await self._client._request("PATCH", self._path, {"name": name})
        return AsyncEnvironment(self._client, name)

    async def remove(self) -> None:
        """Delete the environment with its variables, secrets and versions. Raises `in_use` while sandboxes
        created in it exist.
        """
        await self._client._request("DELETE", self._path)

    async def versions(self, *, before: int | None = None, limit: int | None = None) -> list[EnvironmentVersion]:
        """List the environment's versions and what changed in each, newest first.

        Returns up to `limit` versions, 50 by default and at most 200. Pass `before` to get only versions
        older than that number.
        """
        params = present({"before": before, "limit": limit})
        data = await self._client._request("GET", f"{self._path}/versions", params=params)
        return load(list[EnvironmentVersion], data["versions"])

    async def diff(self, from_version: int, to_version: int) -> EnvironmentDiff:
        """Compare two versions. Returns the names of the variables and secrets that were added, changed or
        removed, not their values.

        Version 0 is the empty environment, before anything was set.
        """
        params = {"from": from_version, "to": to_version}
        return load(EnvironmentDiff, await self._client._request("GET", f"{self._path}/diff", params=params))


class AsyncAgents:
    """The coding agents in every sandbox, such as Claude Code, and the connection each one uses to sign in.

    These methods read and change the `default` environment. For another environment, use
    `client.api.environment_agents()` and `client.api.set_environment_agent()`. Sandboxes get new settings at
    their next start.
    """

    def __init__(self, client: AsyncIsles) -> None:
        self._client = client

    async def get(self, name: str) -> Agent:
        """Get an agent by name, such as `claude-code`, with the connection and model it uses in the `default`
        environment.
        """
        return load(Agent, await self._client._request("GET", f"/v1/agents/{path_part(name)}"))

    async def use(self, name: str, connection: str, *, model: str | Omit | None = OMIT) -> Agent:
        """Turn an agent on in the `default` environment, signed in with `connection`.

        This also attaches the connection to that environment. Raises `not_accepted` if the agent cannot use
        this kind of connection. For `model`, see `set`.
        """
        return await self.set(name, connection=connection, model=model)

    async def set(self, name: str, *, connection: str | Omit | None = OMIT, model: str | Omit | None = OMIT) -> Agent:
        """Change an agent's connection or model in the `default` environment. An argument you leave out stays
        the same.

        `connection=None` turns the agent off, and `model=None` returns to its default model. The model is
        also cleared if the new connection is of another kind, such as a subscription instead of an API key.
        """
        body = given(connection=connection, model=model)
        return load(Agent, await self._client._request("PUT", f"/v1/agents/{path_part(name)}", body))

    async def models(self, name: str, connection: str | None = None) -> AgentModels:
        """List the models an agent can use with `connection`, or with its current connection in the `default`
        environment.

        `listed` is False if the provider did not return a list.
        """
        params = {} if connection is None else {"connection": connection}
        data = await self._client._request("GET", f"/v1/agents/{path_part(name)}/models", params=params)
        return load(AgentModels, data)

    async def clear(self, name: str) -> None:
        """Turn an agent off in the `default` environment. Its connection stays attached until you detach it."""
        await self._client._request("DELETE", f"/v1/agents/{path_part(name)}")

    async def list(self) -> builtins.list[Agent]:
        """List the agents, with the connection and model each one uses in the `default` environment."""
        return load(list[Agent], (await self._client._request("GET", "/v1/agents"))["agents"])


def _connection_or_sign_in(data: Any) -> Connection | SignIn:
    if isinstance(data, dict) and data.get("status") == "pending":
        return load(SignIn, data)
    return load(Connection, data)


class AsyncConnections:
    """The organization's connections, which let sandboxes use an API key or a subscription without holding
    the real credential.

    Isles stores the credential and adds it to the sandbox's requests. No method returns it. Sandboxes get a
    connection at their next start after you attach it to their environment, and lose it immediately when you
    detach it.
    """

    def __init__(self, client: AsyncIsles) -> None:
        self._client = client

    async def get(self, name: str) -> Connection:
        """Get a connection by name. Raises `not_found` if it does not exist."""
        return load(Connection, await self._client._request("GET", f"/v1/connections/{path_part(name)}"))

    async def presets(self) -> list[ConnectionPreset]:
        """List the presets, which fill in a provider's hosts, header and variables. Those with a `sign_in` do
        not work with `create`.
        """
        data = await self._client._request("GET", "/v1/connection-presets")
        return load(list[ConnectionPreset], data["presets"])

    async def create(
        self,
        name: str,
        secret: str,
        *,
        preset: str = "custom",
        hosts: list[str] | None = None,
        header: str | None = None,
        format: str | None = None,
        variables: Mapping[str, str] | None = None,
        mcp: str | None = None,
        attach: bool = True,
    ) -> Connection:
        """Create a connection from an API key, and attach it to the `default` environment unless you pass
        `attach=False`.

        `secret` is the key. For a common provider, name a `preset`, such as `anthropic`. For any other API,
        set `hosts`, `header` and `format`, which is the header's value with `{secret}` in place of the key,
        such as `Bearer {secret}`. `variables` are the environment variables sandboxes get, where `{url}` is
        the connection's address and `{token}` the sandbox's token.

        For an MCP server, set `mcp` to its full HTTPS URL instead of `hosts` and `variables`. The key is sent
        as a bearer token by default.
        """
        parts = {"hosts": hosts, "header": header, "format": format, "variables": variables, "mcp": mcp}
        body = {"name": name, "preset": preset, "secret": secret, **present(parts)}
        made = load(Connection, await self._client._request("POST", "/v1/connections", body))
        return await self.attach(name) if attach else made

    async def update(
        self,
        name: str,
        *,
        secret: str | None = None,
        blocked: bool | None = None,
        repositories: list[str] | None = None,
        permissions: Mapping[str, str] | None = None,
    ) -> Connection:
        """Change a connection. The change applies from the next request.

        `secret` replaces the key, and `blocked=True` refuses every request. `repositories` and `permissions`
        apply only to a GitHub connection. Raises `signed_in` if you pass `secret` for a connection made by
        signing in.
        """
        body = present({"secret": secret, "blocked": blocked, "repositories": repositories, "permissions": permissions})
        return load(Connection, await self._client._request("PATCH", f"/v1/connections/{path_part(name)}", body))

    async def block(self, name: str) -> Connection:
        """Refuse every request that sandboxes send through the connection, until you call `unblock`."""
        return await self.update(name, blocked=True)

    async def unblock(self, name: str) -> Connection:
        """Allow requests through a blocked connection again."""
        return await self.update(name, blocked=False)

    async def remove(self, name: str) -> None:
        """Delete the connection and its credential. Sandboxes lose it immediately. Succeeds if it does not exist."""
        await self._client._request("DELETE", f"/v1/connections/{path_part(name)}")

    async def attach(
        self, name: str, environment: str = "default", *, mcp_agents: list[str] | None = None
    ) -> Connection:
        """Attach the connection to an environment. Its sandboxes can use it from their next start. Raises
        `variable_claimed` if the environment already sets one of the connection's environment variables.

        For an MCP server, `mcp_agents` lists the coding agents to configure: `claude-code`, `codex` or
        `opencode`. It replaces the current selection, which starts empty. Omit it to keep the selection, or
        pass `[]` to clear it.
        """
        path = f"/v1/environments/{path_part(environment)}/connections/{path_part(name)}"
        body = {"mcp_agents": mcp_agents} if mcp_agents is not None else None
        return load(Connection, await self._client._request("PUT", path, body))

    async def detach(self, name: str, environment: str = "default") -> None:
        """Detach the connection from an environment. Its sandboxes lose the connection immediately, and
        agents there that use it are turned off.
        """
        await self._client._request(
            "DELETE", f"/v1/environments/{path_part(environment)}/connections/{path_part(name)}"
        )

    async def attached(self, environment: str = "default") -> list[Connection]:
        """List the connections attached to an environment."""
        data = await self._client._request("GET", f"/v1/environments/{path_part(environment)}/connections")
        return load(list[Connection], data["connections"])

    async def sign_ins(self) -> list[SignInKind]:
        """List the providers that `sign_in` accepts, such as `chatgpt`."""
        return load(list[SignInKind], (await self._client._request("GET", "/v1/sign-ins"))["sign_ins"])

    async def sign_in(self, provider: str, connection: str | None = None) -> SignIn:
        """Start signing in to a subscription, with `chatgpt` or `claude` as the `provider`.

        For `chatgpt`, show the person the returned `url` and the `code` to enter there. For `claude`, they
        run the returned `command`, which prints a token. Then call `finish_sign_in`. The connection is named
        after the provider unless you pass `connection`.
        """
        body = {"provider": provider} if connection is None else {"provider": provider, "connection": connection}
        return load(SignIn, await self._client._request("POST", "/v1/sign-ins", body))

    async def finish_sign_in(self, id: str, token: str | None = None) -> Connection | SignIn:
        """Finish a sign-in and return its `Connection`.

        If the sign-in returned a `code`, call this every `interval` seconds. It returns a `SignIn` until the
        person has entered the code. If it returned a `command`, pass the token that the command printed as
        `token`.
        """
        body = {} if token is None else {"token": token}
        return _connection_or_sign_in(await self._client._request("POST", f"/v1/sign-ins/{path_part(id)}", body))

    async def cancel_sign_in(self, id: str) -> None:
        """Cancel a sign-in that is not finished."""
        await self._client._request("DELETE", f"/v1/sign-ins/{path_part(id)}")

    async def github_install(self, connection: str = "github") -> GitHubInstall:
        """Get the URL where an owner of the GitHub account or organization installs the Isles GitHub App. The
        URL works for an hour.

        GitHub then sends them back with the values that `github_installed` needs. If the connection already
        exists, the URL signs them in to GitHub again instead.
        """
        data = await self._client._request("GET", "/v1/github/install", params={"connection": connection})
        return load(GitHubInstall, data)

    async def github_installed(self, installation_id: int, code: str, state: str) -> Connection:
        """Create the GitHub connection from the values GitHub sends back after the person opens the
        `github_install` URL.

        Reauthorizing keeps the selected repositories and permissions.
        """
        body = {"installation_id": installation_id, "code": code, "state": state}
        return load(Connection, await self._client._request("POST", "/v1/github/install", body))

    async def repositories(self, name: str) -> list[Repository]:
        """List every repository the Isles GitHub App is installed on.

        `access` is the App's access to repository contents: `read`, `write` or `none`.
        """
        data = await self._client._request("GET", f"/v1/connections/{path_part(name)}/repositories")
        return load(list[Repository], data["repositories"])

    async def list(self) -> builtins.list[Connection]:
        return load(list[Connection], (await self._client._request("GET", "/v1/connections"))["connections"])


NodeCall = Callable[..., Awaitable[httpx.Response]]


class AsyncDesktop:
    """Takes screenshots of the sandbox's graphical desktop, and sends it mouse and keyboard input.

    The desktop starts when you first use it or when a program opens a window. Using it wakes a sleeping
    sandbox.
    """

    def __init__(self, node: NodeCall) -> None:
        self._node = node

    async def screenshot(self) -> bytes:
        """Take a screenshot of the desktop. Returns a PNG."""
        return (await self._node("GET", "/v1/desktop/screenshot")).content

    async def input(self, *actions: DesktopAction) -> None:
        """Perform mouse, keyboard and clipboard actions in order, such as
        `{"type": "move", "x": 640, "y": 360}`.

        Returns once the desktop has processed all of them.
        """
        await self._node("POST", "/v1/desktop/input", json={"actions": list(actions)})

    async def click(
        self, x: int, y: int, *, button: Literal["left", "middle", "right"] = "left", count: int = 1
    ) -> None:
        """Click at a position, in pixels from the top left. `count=2` double-clicks."""
        await self.input({"type": "click", "x": x, "y": y, "button": button, "count": count})

    async def move(self, x: int, y: int) -> None:
        """Move the mouse pointer to a position, in pixels from the top left."""
        await self.input({"type": "move", "x": x, "y": y})

    async def drag(
        self, start: tuple[int, int], end: tuple[int, int], button: Literal["left", "middle", "right"] = "left"
    ) -> None:
        """Press a mouse button at `start`, move to `end` and release it. Both are positions in pixels from
        the top left.
        """
        await self.input(
            {"type": "move", "x": start[0], "y": start[1]},
            {"type": "down", "button": button},
            {"type": "move", "x": end[0], "y": end[1]},
            {"type": "up", "button": button},
        )

    async def type(self, text: str) -> None:
        """Type text into the window that has focus, whatever the keyboard layout."""
        await self.input({"type": "text", "text": text})

    async def key(self, key: str) -> None:
        """Press a key or a key combination, such as `enter` or `ctrl+shift+t`."""
        await self.input({"type": "key", "key": key})

    async def scroll(self, dy: int, dx: int = 0) -> None:
        """Scroll by a number of mouse wheel notches. Positive numbers scroll down and right."""
        await self.input({"type": "scroll", "dx": dx, "dy": dy})

    async def clipboard(self) -> str:
        """Get the text on the desktop's clipboard."""
        return (await self._node("GET", "/v1/desktop/clipboard")).content.decode("utf-8", "replace")

    async def set_clipboard(self, text: str) -> None:
        """Replace the text on the desktop's clipboard, ready to paste there."""
        await self.input({"type": "clipboard", "text": text})
