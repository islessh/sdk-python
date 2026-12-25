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
    """Variables and secrets that sandboxes receive as environment variables.

    `client.env` is the default environment, for sandboxes created without naming one.
    `client.environment(name).env` is for sandboxes created with that environment, and `box.env` overrides
    either. A sandbox receives them when it is created and at each start.
    """

    def __init__(self, client: AsyncIsles, path: Callable[[], str]) -> None:
        self._client = client
        self._path = path

    async def replace(self, entries: list[EnvInput]) -> list[EnvEntry]:
        """Replace all entries. Entries not listed are removed."""
        body = {"env": [dict(entry) for entry in entries]}
        return load(list[EnvEntry], (await self._client._request("PUT", self._path(), body))["env"])

    async def set(self, name: str, value: str, *, secret: bool = False) -> EnvEntry:
        """Create or update an entry. A secret's value cannot be read back."""
        body = {"kind": "secret" if secret else "variable", "value": value}
        return load(EnvEntry, await self._client._request("PUT", f"{self._path()}/{path_part(name)}", body))

    async def unset(self, name: str) -> None:
        """Remove an entry. Succeeds if the entry does not exist."""
        await self._client._request("DELETE", f"{self._path()}/{path_part(name)}")

    async def list(self) -> builtins.list[EnvEntry]:
        """List the entries, sorted by name."""
        return load(list[EnvEntry], (await self._client._request("GET", self._path()))["env"])


class AsyncEnvironment:
    """An environment of the organization: variables and secrets to create sandboxes with.

    Each change to its entries creates a new version.
    """

    def __init__(self, client: AsyncIsles, name: str) -> None:
        self.name = name
        self._client = client
        self._path = f"/v1/environments/{path_part(name)}"
        self.env = AsyncEnv(client, lambda: f"{self._path}/env")

    async def info(self) -> EnvironmentInfo:
        """Return the environment's details. Raises `not_found` if it does not exist."""
        return load(EnvironmentInfo, await self._client._request("GET", self._path))

    async def create(self, *, description: str | None = None, copy_from: str | None = None) -> EnvironmentInfo:
        """Create the environment, empty, if it does not exist, and set its description if given. Safe to repeat.

        With `copy_from`, it starts with everything that environment has. Raises `name_taken` if it exists.
        """
        body = present({"description": description, "copy_from": copy_from})
        return load(EnvironmentInfo, await self._client._request("PUT", self._path, body))

    async def rename(self, name: str) -> AsyncEnvironment:
        """Rename it, and return it under the new name. Its sandboxes, snapshots and API keys follow."""
        await self._client._request("PATCH", self._path, {"name": name})
        return AsyncEnvironment(self._client, name)

    async def remove(self) -> None:
        """Remove the environment and its entries. Raises `in_use` while sandboxes created with it exist."""
        await self._client._request("DELETE", self._path)

    async def versions(self, *, before: int | None = None, limit: int | None = None) -> list[EnvironmentVersion]:
        """Return versions, newest first: up to `limit` (default 50), older than `before` if given."""
        params = present({"before": before, "limit": limit})
        data = await self._client._request("GET", f"{self._path}/versions", params=params)
        return load(list[EnvironmentVersion], data["versions"])

    async def diff(self, from_version: int, to_version: int) -> EnvironmentDiff:
        """Return the changes from one version to another, by name. Version 0 is the empty environment."""
        params = {"from": from_version, "to": to_version}
        return load(EnvironmentDiff, await self._client._request("GET", f"{self._path}/diff", params=params))


class AsyncAgents:
    """The coding agents that sandboxes run, and the connection each runs on."""

    def __init__(self, client: AsyncIsles) -> None:
        self._client = client

    async def get(self, name: str) -> Agent:
        return load(Agent, await self._client._request("GET", f"/v1/agents/{path_part(name)}"))

    async def use(self, name: str, connection: str, *, model: str | Omit | None = OMIT) -> Agent:
        """Run the agent on a connection. Attaches the connection to the default environment if needed."""
        return await self.set(name, connection=connection, model=model)

    async def set(self, name: str, *, connection: str | Omit | None = OMIT, model: str | Omit | None = OMIT) -> Agent:
        """Change the agent's connection or model. Arguments left out stay the same, and None clears one."""
        body = given(connection=connection, model=model)
        return load(Agent, await self._client._request("PUT", f"/v1/agents/{path_part(name)}", body))

    async def models(self, name: str, connection: str | None = None) -> AgentModels:
        """Return the models available to the agent on `connection`, or on its current connection."""
        params = {} if connection is None else {"connection": connection}
        data = await self._client._request("GET", f"/v1/agents/{path_part(name)}/models", params=params)
        return load(AgentModels, data)

    async def clear(self, name: str) -> None:
        await self._client._request("DELETE", f"/v1/agents/{path_part(name)}")

    async def list(self) -> builtins.list[Agent]:
        return load(list[Agent], (await self._client._request("GET", "/v1/agents"))["agents"])


def _connection_or_sign_in(data: Any) -> Connection | SignIn:
    if isinstance(data, dict) and data.get("status") == "pending":
        return load(SignIn, data)
    return load(Connection, data)


class AsyncConnections:
    """The organization's connections: credentials that sandboxes use without holding the secret.

    No method returns a secret. A sandbox gets a connection at its next start after the connection is
    attached to its environment, and loses it as soon as it is detached.
    """

    def __init__(self, client: AsyncIsles) -> None:
        self._client = client

    async def get(self, name: str) -> Connection:
        return load(Connection, await self._client._request("GET", f"/v1/connections/{path_part(name)}"))

    async def presets(self) -> list[ConnectionPreset]:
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
        """Create a connection from a preset, or a `custom` one with `hosts`, `header` and `format`.

        `format` is the header value with `{secret}` in place of the secret, such as `Bearer {secret}`.
        With `attach`, every sandbox can use it from its next start.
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
        """Change a connection. `repositories` and `permissions` apply to a GitHub connection."""
        body = present({"secret": secret, "blocked": blocked, "repositories": repositories, "permissions": permissions})
        return load(Connection, await self._client._request("PATCH", f"/v1/connections/{path_part(name)}", body))

    async def block(self, name: str) -> Connection:
        return await self.update(name, blocked=True)

    async def unblock(self, name: str) -> Connection:
        return await self.update(name, blocked=False)

    async def remove(self, name: str) -> None:
        """Remove the connection and its secret. Succeeds if the connection does not exist."""
        await self._client._request("DELETE", f"/v1/connections/{path_part(name)}")

    async def attach(self, name: str, environment: str = "default") -> Connection:
        """Attach the connection to an environment. Its sandboxes can use it from their next start."""
        path = f"/v1/environments/{path_part(environment)}/connections/{path_part(name)}"
        return load(Connection, await self._client._request("PUT", path))

    async def detach(self, name: str, environment: str = "default") -> None:
        """Detach the connection from an environment. Its sandboxes lose it immediately."""
        await self._client._request(
            "DELETE", f"/v1/environments/{path_part(environment)}/connections/{path_part(name)}"
        )

    async def attached(self, environment: str = "default") -> list[Connection]:
        data = await self._client._request("GET", f"/v1/environments/{path_part(environment)}/connections")
        return load(list[Connection], data["connections"])

    async def sign_ins(self) -> list[SignInKind]:
        return load(list[SignInKind], (await self._client._request("GET", "/v1/sign-ins"))["sign_ins"])

    async def sign_in(self, provider: str, connection: str | None = None) -> SignIn:
        """Start a sign-in to a subscription. The person then opens `url` and enters `code`, or runs `command`."""
        body = {"provider": provider} if connection is None else {"provider": provider, "connection": connection}
        return load(SignIn, await self._client._request("POST", "/v1/sign-ins", body))

    async def finish_sign_in(self, id: str, token: str | None = None) -> Connection | SignIn:
        """Continue a sign-in: pass the token for a `token` sign-in, or nothing for a `device` one.

        Returns the pending `SignIn` until the person has entered the code, then the `Connection`.
        """
        body = {} if token is None else {"token": token}
        return _connection_or_sign_in(await self._client._request("POST", f"/v1/sign-ins/{path_part(id)}", body))

    async def cancel_sign_in(self, id: str) -> None:
        await self._client._request("DELETE", f"/v1/sign-ins/{path_part(id)}")

    async def github_install(self, connection: str = "github") -> GitHubInstall:
        """Return the URL where a person installs the GitHub App, and the `state` GitHub returns with them."""
        data = await self._client._request("GET", "/v1/github/install", params={"connection": connection})
        return load(GitHubInstall, data)

    async def github_installed(self, installation_id: int, code: str, state: str) -> Connection:
        """Create the connection from the values GitHub returns after the installation."""
        body = {"installation_id": installation_id, "code": code, "state": state}
        return load(Connection, await self._client._request("POST", "/v1/github/install", body))

    async def repositories(self, name: str) -> list[Repository]:
        """The repositories a GitHub connection's installation can reach."""
        data = await self._client._request("GET", f"/v1/connections/{path_part(name)}/repositories")
        return load(list[Repository], data["repositories"])

    async def list(self) -> builtins.list[Connection]:
        return load(list[Connection], (await self._client._request("GET", "/v1/connections"))["connections"])


NodeCall = Callable[..., Awaitable[httpx.Response]]


class AsyncDesktop:
    """The sandbox's desktop: screenshots and input. It starts on first use or when a program opens a window."""

    def __init__(self, node: NodeCall) -> None:
        self._node = node

    async def screenshot(self) -> bytes:
        """Return the screen as a PNG."""
        return (await self._node("GET", "/v1/desktop/screenshot")).content

    async def input(self, *actions: DesktopAction) -> None:
        """Perform actions in order. Returns once the display has processed them all."""
        await self._node("POST", "/v1/desktop/input", json={"actions": list(actions)})

    async def click(
        self, x: int, y: int, *, button: Literal["left", "middle", "right"] = "left", count: int = 1
    ) -> None:
        await self.input({"type": "click", "x": x, "y": y, "button": button, "count": count})

    async def move(self, x: int, y: int) -> None:
        await self.input({"type": "move", "x": x, "y": y})

    async def drag(
        self, start: tuple[int, int], end: tuple[int, int], button: Literal["left", "middle", "right"] = "left"
    ) -> None:
        """Press at one position and release at another."""
        await self.input(
            {"type": "move", "x": start[0], "y": start[1]},
            {"type": "down", "button": button},
            {"type": "move", "x": end[0], "y": end[1]},
            {"type": "up", "button": button},
        )

    async def type(self, text: str) -> None:
        """Type text, whatever the keyboard layout."""
        await self.input({"type": "text", "text": text})

    async def key(self, key: str) -> None:
        """Press a key or a combination, such as `enter` or `ctrl+shift+t`."""
        await self.input({"type": "key", "key": key})

    async def scroll(self, dy: int, dx: int = 0) -> None:
        """Scroll by wheel notches. Down and right are positive."""
        await self.input({"type": "scroll", "dx": dx, "dy": dy})

    async def clipboard(self) -> str:
        """Return the text on the sandbox's clipboard."""
        return (await self._node("GET", "/v1/desktop/clipboard")).content.decode("utf-8", "replace")

    async def set_clipboard(self, text: str) -> None:
        """Put text on the sandbox's clipboard, for the next paste there."""
        await self.input({"type": "clipboard", "text": text})
