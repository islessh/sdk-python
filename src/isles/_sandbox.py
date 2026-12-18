from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from dataclasses import asdict
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote

import httpx

from ._command import AsyncCommand, AsyncRunner, Options, Stdin
from ._decode import load
from ._errors import IslesError
from ._exec import AsyncProcess, Connection, Listener
from ._resources import AsyncDesktop, AsyncEnv, path_part, present, require_https
from ._shell import Argv, Template
from .types import (
    Egress,
    EgressParam,
    Health,
    MetricKind,
    MetricsRange,
    NodeAccess,
    Operation,
    Port,
    SandboxInfo,
    SandboxMetrics,
    SandboxState,
    Snapshot,
    Ssh,
)

if TYPE_CHECKING:
    from ._client import AsyncIsles

_REFRESH_MARGIN_SECONDS = 120
"""Fetch a new node token this long before the current one expires."""


def _may_not_use() -> IslesError:
    return IslesError("forbidden", "this action requires the sandboxes:use permission", 403)


def egress_body(policy: Egress | EgressParam) -> dict[str, Any]:
    if isinstance(policy, Egress):
        return present(asdict(policy))
    return dict(policy)


def metrics_params(
    range: MetricsRange | None, metrics: list[MetricKind] | None, names: list[str] | None = None
) -> dict[str, str]:
    params: dict[str, str] = {}
    if range is not None:
        params["range"] = range
    if metrics is not None:
        params["metrics"] = ",".join(metrics)
    if names is not None:
        params["names"] = ",".join(names)
    return params


class AsyncSandbox:
    """A sandbox. `box.run(...)` runs a command in it, and its other methods manage it."""

    def __init__(self, client: AsyncIsles, info: SandboxInfo) -> None:
        self._client = client
        self._info = info
        self._connection = Connection(self._access)
        self._runner = AsyncRunner(self._connection, Options())
        self.desktop = AsyncDesktop(self._node)
        """The sandbox's desktop: screenshots and input."""
        self.env = AsyncEnv(client, lambda: f"{self._path}/env")
        """The sandbox's own variables and secrets. They override its environments' and apply at its next start."""

    def __repr__(self) -> str:
        return f"<AsyncSandbox {self._info.name} {self._info.state}>"

    @property
    def name(self) -> str:
        return self._info.name

    @property
    def health(self) -> Health:
        return self._info.health

    @property
    def operation(self) -> Operation | None:
        return self._info.operation

    @property
    def state(self) -> SandboxState:
        """The state as of the last API call for this sandbox. `refresh()` updates it."""
        return self._info.state

    @property
    def info(self) -> SandboxInfo:
        return self._info

    @property
    def ssh(self) -> Ssh:
        """The SSH address: `ssh -p <port> <user>@<host>`, with a key added through `add_ssh_key`."""
        return self._info.ssh

    @property
    def token(self) -> str:
        """The token for the sandbox's private ports. Send it as `Authorization: Bearer`."""
        if self._info.url_token is None:
            raise _may_not_use()
        return self._info.url_token

    @property
    def _path(self) -> str:
        return f"/v1/sandboxes/{path_part(self._info.name)}"

    async def _call(self, method: str, suffix: str = "", body: Any = None) -> SandboxInfo:
        response = await self._client._request(method, self._path + suffix, body)
        current = load(SandboxInfo, response)
        if current.id != self._info.id:
            await self._connection.close()
            raise IslesError("replaced", "the original sandbox was deleted")
        if current.revision >= self._info.revision:
            self._info = current
        return self._info

    async def _access(self, refresh: bool) -> NodeAccess:
        node = self._info.node
        if refresh or node is None or node.expires_at - time.time() < _REFRESH_MARGIN_SECONDS:
            await self.refresh()
        node = self._info.node
        if node is None:
            raise _may_not_use()
        require_https(node.url, "the address of the sandbox's node")
        return node

    async def refresh(self) -> AsyncSandbox:
        """Fetch the sandbox's current state and a fresh node token."""
        await self._call("GET")
        return self

    def url(self, port: int, *, with_token: bool = False) -> str:
        """Return the HTTPS URL of a port: `https://<name>--<port>.<domain>/`.

        Ports are private unless exposed, and a request to a private port needs the sandbox's token.
        `with_token` adds the token to the URL, for opening in a browser.
        """
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise IslesError("invalid", f"{port!r} is not a valid port: use an integer from 1 to 65535")
        first, dot, rest = self._info.host.partition(".")
        url = f"https://{first}--{port}{dot}{rest}/"
        exposed = any(entry.port == port and entry.kind == "https" for entry in self._info.ports)
        if with_token and not exposed:
            url += f"?isles_token={quote(self.token, safe='')}"
        return url

    def run(
        self,
        command: Template | Argv,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        user: str | None = None,
        stdin: Stdin | None = None,
        check: bool | None = None,
        timeout: float | None = None,
        on_stdout: Listener | None = None,
        on_stderr: Listener | None = None,
    ) -> AsyncCommand:
        """Make a command from a template string or a list of arguments. It runs when awaited or read.

        `box.run(t"grep {pattern} {path}")` runs a shell script in which the shell reads each
        interpolated value as text, never as syntax. `box.run(["grep", pattern, path])` runs the
        program directly. A command that fails raises `ExecError` unless `check=False`. `timeout` is
        in seconds: the command then receives TERM, and KILL 5 seconds later.
        """
        return self._runner.run(
            command,
            cwd=cwd,
            env=env,
            user=user,
            stdin=stdin,
            check=check,
            timeout=timeout,
            on_stdout=on_stdout,
            on_stderr=on_stderr,
        )

    def sh(
        self,
        script: str,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        user: str | None = None,
        stdin: Stdin | None = None,
        check: bool | None = None,
        timeout: float | None = None,
        on_stdout: Listener | None = None,
        on_stderr: Listener | None = None,
    ) -> AsyncCommand:
        """Make a command from a shell script, used as is. Quote any value in it with `quote()`."""
        return self._runner.sh(
            script,
            cwd=cwd,
            env=env,
            user=user,
            stdin=stdin,
            check=check,
            timeout=timeout,
            on_stdout=on_stdout,
            on_stderr=on_stderr,
        )

    def using(
        self,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        user: str | None = None,
        check: bool | None = None,
        timeout: float | None = None,
    ) -> AsyncRunner:
        """Return a runner whose commands have these defaults. A command can override them.

        `app = box.using(cwd="/home/user/app", env={"CI": "1"})`, then `await app.run(t"npm test")`.
        """
        return self._runner.using(cwd=cwd, env=env, user=user, check=check, timeout=timeout)

    async def spawn(
        self,
        argv: Argv,
        *,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
        user: str | None = None,
        stdin: bool = False,
        on_stdout: Listener | None = None,
        on_stderr: Listener | None = None,
    ) -> AsyncProcess:
        """Start a process without waiting for it. It keeps running after this program exits."""
        return await self._connection.spawn(
            list(argv), env=env, cwd=cwd, user=user, stdin=stdin, on_stdout=on_stdout, on_stderr=on_stderr
        )

    async def attach(
        self,
        process_id: int,
        from_seq: int = 0,
        *,
        on_stdout: Listener | None = None,
        on_stderr: Listener | None = None,
    ) -> AsyncProcess:
        """Follow a process started earlier, by its `process_id`, from output number `from_seq` on."""
        return await self._connection.attach(process_id, from_seq, on_stdout=on_stdout, on_stderr=on_stderr)

    async def _node(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        content: bytes | None = None,
        json: Any = None,
    ) -> httpx.Response:
        """Send a request to the sandbox's node.

        The sandbox can move to another node while its token is still valid. An unreachable node on a read or a
        401 (the sandbox is not on that node, or the token expired) gets one retry with fresh access.
        """
        http = self._client._http()
        attempt = 0
        while True:
            access = await self._access(attempt > 0)
            try:
                response = await http.request(
                    method,
                    access.url + path,
                    params=params,
                    content=content,
                    json=json,
                    headers={"authorization": f"Bearer {access.token}"},
                    follow_redirects=False,
                )
            except httpx.TransportError as error:
                if attempt == 0 and method == "GET":
                    attempt += 1
                    continue
                raise IslesError("unreachable", f"could not reach the sandbox's node: {error}") from error
            if response.is_success:
                return response
            if response.status_code == 401 and attempt == 0:
                attempt += 1
                continue
            status = response.status_code
            if status == 404:
                code = "not_found"
            elif status == 409:
                code = "wrong_state"
            else:
                code = "file_error" if path.startswith("/v1/files") else "node_error"
            raise IslesError(code, response.text.strip() or response.reason_phrase, status)

    async def write(self, path: str, data: str | bytes, *, mode: int | None = None) -> None:
        """Write a file, creating its directories. `mode` is like `0o644`."""
        params = {"path": path} if mode is None else {"path": path, "mode": format(mode, "o")}
        await self._node("PUT", "/v1/files", params=params, content=data.encode() if isinstance(data, str) else data)

    async def read(self, path: str) -> bytes:
        """Read a file as bytes. Raises `not_found` if it does not exist."""
        return (await self._node("GET", "/v1/files", params={"path": path})).content

    async def read_text(self, path: str) -> str:
        """Read a file as UTF-8 text."""
        return (await self.read(path)).decode("utf-8", "replace")

    async def fork(self, copies: int | list[str] = 1) -> list[AsyncSandbox]:
        """Copy the running sandbox, memory included, as a number of copies or under the given names.

        Each copy continues from the same instant with the same files and processes, and has this
        sandbox's environment.
        """
        body = {"count": copies} if isinstance(copies, int) else {"names": list(copies)}
        data = await self._client._request("POST", f"{self._path}/fork", body)
        return [AsyncSandbox(self._client, info) for info in load(list[SandboxInfo], data["sandboxes"])]

    async def stop(self) -> AsyncSandbox:
        """Shut down the sandbox. Its disk survives, and the next start boots a new guest."""
        await self._connection.close()
        await self._call("POST", "/stop")
        return self

    async def start(self) -> AsyncSandbox:
        """Start a stopped sandbox. It receives its current variables and secrets."""
        await self._call("POST", "/start")
        return await self._started()

    async def resize(self, size: Literal[1, 2, 4, 8], *, restart: bool = False) -> AsyncSandbox:
        """Change CPU and memory. Each unit provides 2 vCPUs and 4 GiB of memory.

        A stopped sandbox stays stopped. For a running or sleeping sandbox, use
        `restart=True` to end its processes and restart with the same disk.
        """
        if type(size) is not int or size not in (1, 2, 4, 8) or not isinstance(restart, bool):
            raise IslesError("invalid", "Expected size 1, 2, 4 or 8 and a boolean restart flag")
        previous = self.info.size
        await self._call("PATCH", "", {"size": size, "restart": restart})
        if self.info.size != previous:
            await self._connection.close()
        return await self._started()

    async def _started(self) -> AsyncSandbox:
        if self.operation not in {"start", "restore", "create"}:
            return self

        async def poll() -> None:
            interval = 0.1
            while self.operation in {"start", "restore", "create"}:
                await asyncio.sleep(interval)
                await self.refresh()
                interval = min(1.0, interval * 2)

        try:
            await asyncio.wait_for(poll(), 90)
        except asyncio.TimeoutError as error:
            raise IslesError("timeout", "sandbox startup deadline exceeded") from error
        if self.state != "running" or self.health != "healthy":
            raise IslesError("unavailable", f"sandbox {self.name} failed to start", 503)
        return self

    async def sleep(self) -> AsyncSandbox:
        """Put the running sandbox to sleep now. The next command, file call or request wakes it."""
        await self._connection.close()
        await self._node("POST", "/v1/sleep")
        # The node answers once the sandbox is asleep. The API learns of it a moment later.
        self._info.state = "sleeping"
        return self

    async def metrics(
        self, *, range: MetricsRange | None = None, metrics: list[MetricKind] | None = None
    ) -> SandboxMetrics:
        """Return the sandbox's CPU, memory, network and disk use over the last hour or a longer range.

        The request does not wake the sandbox or keep it awake.
        """
        data = await self._client._request("GET", f"{self._path}/metrics", params=metrics_params(range, metrics))
        return load(SandboxMetrics, data)

    async def snapshot(self) -> Snapshot:
        """Take a snapshot. Create sandboxes from it with `client.sandbox(name, from_snapshot=snapshot.id)`."""
        return load(Snapshot, await self._client._request("POST", f"{self._path}/snapshots"))

    async def set_egress(self, policy: Egress | EgressParam) -> AsyncSandbox:
        """Set the outbound connections the sandbox can make: `{"mode": "deny"}`, or `allow` with `domains`."""
        await self._call("PUT", "/egress", egress_body(policy))
        return self

    async def set_spend_cap(self, micros: int | None) -> AsyncSandbox:
        """Set the sandbox's spend cap per calendar month (UTC), in micro-dollars. None removes the cap."""
        await self._call("PATCH", "", {"spend_cap_micros": micros})
        return self

    async def set_idle_timeout(self, seconds: int) -> AsyncSandbox:
        """Set the seconds of inactivity before the sandbox goes to sleep. 0 means it never sleeps."""
        await self._call("PATCH", "", {"idle_timeout": seconds})
        return self

    async def expose(self, port: int, *, raw: bool = False) -> Port:
        """Open a port to anyone and return its public address.

        By default the port is served over HTTPS at its URL, with no token. With `raw`, for services
        that are not HTTP, the port gets its own TCP and UDP address, which stays the same while the
        port is exposed.
        """
        await self._call("PUT", f"/ports/{port}", {"kind": "raw" if raw else "https"})
        for entry in self._info.ports:
            if entry.port == port:
                return entry
        raise IslesError("invalid_response", f"the API did not list port {port} as exposed")

    async def unexpose(self, port: int) -> None:
        """Stop exposing a port, over HTTPS or raw."""
        await self._call("DELETE", f"/ports/{port}")

    async def delete(self) -> None:
        """Delete the sandbox and everything in it. Succeeds if it does not exist."""
        await self._connection.close()
        await self._client._request("DELETE", self._path)

    async def close(self) -> None:
        """Close the connection to the sandbox. Processes in it keep running."""
        await self._connection.close()
