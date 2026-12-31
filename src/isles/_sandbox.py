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


def check_size(size: int) -> None:
    if type(size) is not int or size not in (1, 2, 4, 8):
        raise IslesError("invalid", "Expected size 1, 2, 4 or 8")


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
    """A sandbox is a Linux machine that you run commands in. Get one from `client.sandbox()`.

    Use `run` to run a command, `write` and `read` for files, and `url` to open a port. Running a command,
    using a file or sending a request to a port wakes a sleeping sandbox, but not a stopped one.
    """

    def __init__(self, client: AsyncIsles, info: SandboxInfo) -> None:
        self._client = client
        self._info = info
        self._connection = Connection(self._access)
        self._runner = AsyncRunner(self._connection, Options())
        self.desktop = AsyncDesktop(self._node)
        """The sandbox's graphical desktop, for screenshots, mouse and keyboard input."""
        self.env = AsyncEnv(client, lambda: f"{self._path}/env")
        """Variables and secrets set on this sandbox. They replace those of its environment from its next start."""

    def __repr__(self) -> str:
        return f"<AsyncSandbox {self._info.name} {self._info.state}>"

    @property
    def name(self) -> str:
        return self._info.name

    @property
    def health(self) -> Health:
        """`healthy` when nothing is wrong. `unreachable` means Isles cannot contact the server the sandbox
        runs on. `refresh()` updates it.
        """
        return self._info.health

    @property
    def operation(self) -> Operation | None:
        """The change Isles is making to the sandbox, such as `restore`, or None. `refresh()` updates it."""
        return self._info.operation

    @property
    def state(self) -> SandboxState:
        """`running`, `sleeping` or `stopped`, as of the last API call for this sandbox. `refresh()` updates it."""
        return self._info.state

    @property
    def info(self) -> SandboxInfo:
        """All details of the sandbox, such as its size and public ports, as of the last API call. `refresh()`
        updates them.
        """
        return self._info

    @property
    def ssh(self) -> Ssh:
        """The host, port and user for SSH: `ssh -p <port> <user>@<host>`. Add your public key with
        `client.add_ssh_key()` first.
        """
        return self._info.ssh

    @property
    def token(self) -> str:
        """The token for the sandbox's private ports. Send it as `Authorization: Bearer <token>`.

        Raises `forbidden` if the API key does not have the `sandboxes:use` permission.
        """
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
        """Get the sandbox's current details from the API, and return this same object. This does not wake or
        start the sandbox.
        """
        await self._call("GET")
        return self

    def url(self, port: int, *, with_token: bool = False) -> str:
        """Return the HTTPS URL of a port: `https://<name>--<port>.<domain>/`.

        A port is private until you call `expose`, and requests to it need `token`. `with_token=True` adds the
        token to the URL of a private port, so that it opens in a browser.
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
        """Make a command from a template string or a list of arguments. It starts when you await it or read
        its output.

        `run(t"grep {pattern} {path}")` runs a shell script. The shell reads each inserted value as text,
        never as syntax. A list becomes one word per item. Template strings need Python 3.14 or later.
        `run(["grep", pattern, path])` runs the program directly, without a shell.

        By default the command runs in the home directory of the sandbox's default user. `cwd`, `env` and
        `user` change the working directory, add environment variables and pick another user. `stdin` is the
        command's input: text, bytes, a file opened for reading, an iterable of chunks, or another command,
        whose stdout it reads.

        A command that fails raises `ExecError`, or returns its result if you pass `check=False`. `timeout` is
        in seconds: at the limit the command gets TERM, then KILL 5 seconds later if it is still running.
        `on_stdout` and `on_stderr` get each chunk of output as bytes when it arrives.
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
        """Make a command from a shell script in a plain string, which runs exactly as written. It starts when
        you await it or read its output.

        Put `quote()` around any value you insert, so that the shell cannot run it as code. The options are
        the same as for `run`.
        """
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
        """Return a runner: an object that runs commands in the same sandbox with the settings you give it.

        The settings are the working directory, environment variables, user, time limit in seconds, and
        whether a failed command raises `ExecError`. For example,
        `app = box.using(cwd="/home/user/app", env={"CI": "1"})`, then `await app.run(["npm", "test"])`. A
        setting you pass to a single command replaces the runner's, and `env` adds to it. Commands you run on
        `box` and processes you `spawn` do not use the runner's settings.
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
        """Start a program in the background and return once it has started, without waiting for it to exit.

        It keeps running after this program exits, and the sandbox does not go to sleep until it ends. `argv`
        is the program and its arguments, run without a shell. Pass `stdin=True` to write to it later.
        `on_stdout` and `on_stderr` get each chunk of output as bytes when it arrives.
        """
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
        """Follow a process that is already in the sandbox, by its `process_id`.

        `from_seq` is the number of the first chunk of output you want. The default, 0, gives all the output
        the sandbox still has, then new output as it arrives.
        """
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
        """Write a file, replacing it if it exists. Creates missing directories.

        A relative `path` starts in the home directory of the sandbox's default user. `mode` sets the file's
        permissions, such as `0o755`. Without it, an existing file keeps its permissions and a new one gets
        `0o644`.
        """
        params = {"path": path} if mode is None else {"path": path, "mode": format(mode, "o")}
        await self._node("PUT", "/v1/files", params=params, content=data.encode() if isinstance(data, str) else data)

    async def read(self, path: str) -> bytes:
        """Read a file as bytes. Raises `not_found` if it does not exist."""
        return (await self._node("GET", "/v1/files", params={"path": path})).content

    async def read_text(self, path: str) -> str:
        """Read a file as UTF-8 text. Raises `not_found` if it does not exist."""
        return (await self.read(path)).decode("utf-8", "replace")

    async def fork(self, copies: int | list[str] = 1) -> list[AsyncSandbox]:
        """Copy the sandbox, with its memory and running processes. Pass a number of copies, or a list of
        names for them.

        The copies continue from the same point, and this sandbox keeps running. A sleeping sandbox is woken
        first. A stopped one raises `wrong_state`. Each copy has the same size, environment, variables,
        outbound access and public HTTPS ports. Makes at most 64 copies.
        """
        body = {"count": copies} if isinstance(copies, int) else {"names": list(copies)}
        data = await self._client._request("POST", f"{self._path}/fork", body)
        return [AsyncSandbox(self._client, info) for info in load(list[SandboxInfo], data["sandboxes"])]

    async def stop(self) -> AsyncSandbox:
        """Shut down the sandbox. This ends all processes and discards memory, but keeps files. It stays off
        until you start it.
        """
        await self._connection.close()
        await self._call("POST", "/stop")
        return self

    async def start(self) -> AsyncSandbox:
        """Start a stopped sandbox, or wake a sleeping one. Returns once it is running.

        A stopped sandbox boots from its disk with the current variables and secrets. Starting a running
        sandbox does nothing.
        """
        await self._call("POST", "/start")
        return await self._started()

    async def resize(self, size: Literal[1, 2, 4, 8], *, restart: bool = False) -> AsyncSandbox:
        """Change the size to 1, 2, 4 or 8 units. 1 unit is 1 vCPU and 2 GiB of memory.

        A stopped sandbox stays stopped. A running or sleeping one raises `wrong_state` unless you pass
        `restart=True`, which ends its processes and restarts it with the same files.
        """
        check_size(size)
        if not isinstance(restart, bool):
            raise IslesError("invalid", "Expected a boolean restart flag")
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
        """Put the sandbox to sleep now. The next command, file call or request to a port wakes it, and its
        processes continue.
        """
        await self._connection.close()
        await self._node("POST", "/v1/sleep")
        # The node answers once the sandbox is asleep. The API learns of it a moment later.
        self._info.state = "sleeping"
        return self

    async def metrics(
        self, *, range: MetricsRange | None = None, metrics: list[MetricKind] | None = None
    ) -> SandboxMetrics:
        """Get the sandbox's CPU, memory, network and disk use over time. This does not wake the sandbox or
        keep it awake.

        `range` is the last hour, `1h`, unless you pass `24h`, `7d` or `30d`. `metrics` limits the result to
        some kinds. Add `connections` to it for the traffic through each connection.
        """
        data = await self._client._request("GET", f"{self._path}/metrics", params=metrics_params(range, metrics))
        return load(SandboxMetrics, data)

    async def snapshot(self) -> Snapshot:
        """Save a copy of the sandbox. Create new sandboxes from it with
        `client.sandbox(name, from_snapshot=snapshot.id)`.

        The snapshot of a running sandbox includes its memory. The snapshot of a stopped one has only its
        files.
        """
        return load(Snapshot, await self._client._request("POST", f"{self._path}/snapshots"))

    async def set_egress(self, policy: Egress | EgressParam) -> AsyncSandbox:
        """Set which addresses the sandbox can connect to. The change applies immediately.

        Pass `{"mode": "open"}` for all, `{"mode": "deny"}` for none, or
        `{"mode": "allow", "domains": ["github.com"]}` for only the ones you list. `cidrs` lists IP address
        ranges.
        """
        await self._call("PUT", "/egress", egress_body(policy))
        return self

    async def set_spend_cap(self, micros: int | None) -> AsyncSandbox:
        """Set the most the sandbox can cost in a calendar month (UTC), in micro-dollars: 1,000,000 is $1.
        None removes the cap.

        Isles stops the sandbox when it reaches the cap.
        """
        await self._call("PATCH", "", {"spend_cap_micros": micros})
        return self

    async def set_idle_timeout(self, seconds: int) -> AsyncSandbox:
        """Set how many seconds the sandbox stays running without use before it goes to sleep. 0 turns off
        automatic sleep.
        """
        await self._call("PATCH", "", {"idle_timeout": seconds})
        return self

    async def expose(self, port: int, *, raw: bool = False) -> Port:
        """Make a port public, so that anyone can open it without a token. Returns the port with its public
        address.

        The port is served over HTTPS at its usual URL. For traffic that is not HTTP, pass `raw=True`: the
        port gets its own address for TCP and UDP, which stays the same while the port is public.
        """
        await self._call("PUT", f"/ports/{port}", {"kind": "raw" if raw else "https"})
        for entry in self._info.ports:
            if entry.port == port:
                return entry
        raise IslesError("invalid_response", f"the API did not list port {port} as exposed")

    async def unexpose(self, port: int) -> None:
        """Make a public port private again. This works for HTTPS and raw ports."""
        await self._call("DELETE", f"/ports/{port}")

    async def delete(self) -> None:
        """Delete the sandbox and its files. Snapshots you took of it are kept. Succeeds if the sandbox does
        not exist.
        """
        await self._connection.close()
        await self._client._request("DELETE", self._path)

    async def close(self) -> None:
        """Close this program's connection to the sandbox. The sandbox and its processes keep running."""
        await self._connection.close()
