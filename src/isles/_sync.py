"""The sync client. Each method runs the async implementation and waits for it."""

from __future__ import annotations

import builtins
from collections.abc import Generator, Iterable, Mapping
from datetime import datetime
from types import TracebackType
from typing import Any, Literal

from ._client import DEFAULT_TIMEOUT, AsyncIsles
from ._command import AsyncCommand, AsyncRunner, Readable
from ._errors import CommandResult
from ._exec import AsyncProcess, Listener
from ._portal import portal
from ._resources import OMIT, AsyncAgents, AsyncConnections, AsyncDesktop, AsyncEnv, AsyncEnvironment, Omit
from ._sandbox import AsyncSandbox
from ._shell import Argv, Template
from .control import Control
from .types import (
    Agent,
    AgentModels,
    ApiKey,
    Billing,
    Connection,
    ConnectionPreset,
    CreatedApiKey,
    DesktopAction,
    Egress,
    EgressParam,
    EnvEntry,
    EnvInput,
    EnvironmentDiff,
    EnvironmentInfo,
    EnvironmentVersion,
    Exit,
    GitHubInstall,
    Health,
    Ledger,
    MetricKind,
    Metrics,
    MetricsRange,
    Operation,
    Permission,
    Port,
    Repository,
    SandboxInfo,
    SandboxMetrics,
    SandboxState,
    SignIn,
    SignInKind,
    Snapshot,
    Ssh,
    SshKey,
    Usage,
    UsageDays,
    Whoami,
)


def _stdin(source: str | bytes | Command | Readable | Iterable[str | bytes] | None) -> Any:
    return source._inner if isinstance(source, Command) else source


class Process:
    """A process running in a sandbox, from `spawn` or `attach`. Output listeners run on the SDK's thread."""

    def __init__(self, inner: AsyncProcess) -> None:
        self._inner = inner

    def __repr__(self) -> str:
        return f"<Process {self._inner.process_id}>"

    @property
    def process_id(self) -> int:
        """The process's ID in the sandbox. Pass it to `attach` from any program to follow the process."""
        return self._inner.process_id

    @property
    def last_seq(self) -> int:
        """The sequence number of the last output received. Attaching again continues after it."""
        return self._inner.last_seq

    @property
    def done(self) -> bool:
        return self._inner.done

    def wait(self) -> Exit:
        """Wait for the process to exit. Raises `IslesError` if the SDK can no longer follow it."""
        return portal.call(self._inner.wait())

    def write(self, data: str | bytes) -> None:
        """Send bytes to the process's stdin. Needs `stdin=True` at spawn."""
        portal.call(self._inner.write(data))

    def close_stdin(self) -> None:
        portal.call(self._inner.close_stdin())

    def kill(self, signal: int = 15) -> None:
        """Send a signal to the process's process group: 15 is TERM, 9 is KILL, 2 is INT."""
        portal.call(self._inner.kill(signal))

    def detach(self) -> None:
        """Stop following the process. It keeps running in the sandbox."""
        portal.loop().call_soon_threadsafe(self._inner.detach)


class Command:
    """A command in a sandbox. It runs when a method such as `wait()`, `text()` or `lines()` is first called.

    It runs once: calling those methods again reuses the result. A command that fails raises
    `ExecError` unless it was made with `check=False`.
    """

    def __init__(self, inner: AsyncCommand) -> None:
        self._inner = inner

    def __repr__(self) -> str:
        return f"<Command {self._inner.command!r}>"

    @property
    def command(self) -> str:
        """The script, or the arguments joined by spaces."""
        return self._inner.command

    def wait(self) -> CommandResult:
        """Run the command if it has not started, and wait for its exit code, stdout and stderr."""
        return portal.call(self._inner.wait())

    def text(self) -> str:
        """Stdout as text, without the trailing newline."""
        return portal.call(self._inner.text())

    def json(self) -> Any:
        """Stdout parsed as JSON."""
        return portal.call(self._inner.json())

    def lines(self) -> Generator[str, None, None]:
        """Stdout line by line as the lines arrive, without line endings.

        Leaving the loop early stops the command with TERM. A failed command raises `ExecError`
        after the last line, unless it was made with `check=False`.
        """
        return portal.iterate(self._inner.lines())

    def kill(self, signal: int = 15) -> None:
        """Send a signal to the command's process group: 15 is TERM, 9 is KILL, 2 is INT."""
        portal.call(self._inner.kill(signal))

    def bytes(self) -> builtins.bytes:
        """Stdout as bytes, exactly as the command wrote them."""
        return portal.call(self._inner.bytes())


class Runner:
    """Runs commands with default options. `box.using(...)` returns one."""

    def __init__(self, inner: AsyncRunner) -> None:
        self._inner = inner

    def run(
        self,
        command: Template | Argv,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        user: str | None = None,
        stdin: str | bytes | Command | Readable | Iterable[str | bytes] | None = None,
        check: bool | None = None,
        timeout: float | None = None,
        on_stdout: Listener | None = None,
        on_stderr: Listener | None = None,
    ) -> Command:
        """Make a command from a template string or a list of arguments. See `Sandbox.run`."""
        return Command(
            self._inner.run(
                command,
                cwd=cwd,
                env=env,
                user=user,
                stdin=_stdin(stdin),
                check=check,
                timeout=timeout,
                on_stdout=on_stdout,
                on_stderr=on_stderr,
            )
        )

    def sh(
        self,
        script: str,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        user: str | None = None,
        stdin: str | bytes | Command | Readable | Iterable[str | bytes] | None = None,
        check: bool | None = None,
        timeout: float | None = None,
        on_stdout: Listener | None = None,
        on_stderr: Listener | None = None,
    ) -> Command:
        """Make a command from a shell script, used as is. Quote any value in it with `quote()`."""
        return Command(
            self._inner.sh(
                script,
                cwd=cwd,
                env=env,
                user=user,
                stdin=_stdin(stdin),
                check=check,
                timeout=timeout,
                on_stdout=on_stdout,
                on_stderr=on_stderr,
            )
        )

    def using(
        self,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        user: str | None = None,
        check: bool | None = None,
        timeout: float | None = None,
    ) -> Runner:
        """Return a runner that adds these defaults to this one's. Environment variables merge, the rest replace."""
        return Runner(self._inner.using(cwd=cwd, env=env, user=user, check=check, timeout=timeout))


class Env:
    """Variables and secrets that sandboxes receive as environment variables.

    `client.env` is the default environment, for sandboxes created without naming one.
    `client.environment(name).env` is for sandboxes created with that environment, and `box.env` overrides
    either. A sandbox receives them when it is created and at each start.
    """

    def __init__(self, inner: AsyncEnv) -> None:
        self._inner = inner

    def replace(self, entries: list[EnvInput]) -> list[EnvEntry]:
        """Replace all entries. Entries not listed are removed."""
        return portal.call(self._inner.replace(entries))

    def set(self, name: str, value: str, *, secret: bool = False) -> EnvEntry:
        """Create or update an entry. A secret's value cannot be read back."""
        return portal.call(self._inner.set(name, value, secret=secret))

    def unset(self, name: str) -> None:
        """Remove an entry. Succeeds if the entry does not exist."""
        portal.call(self._inner.unset(name))

    def list(self) -> builtins.list[EnvEntry]:
        """List the entries, sorted by name."""
        return portal.call(self._inner.list())


class Environment:
    """An environment of the organization: variables and secrets to create sandboxes with."""

    def __init__(self, inner: AsyncEnvironment) -> None:
        self._inner = inner
        self.name = inner.name
        self.env = Env(inner.env)

    def info(self) -> EnvironmentInfo:
        """Return the environment's details. Raises `not_found` if it does not exist."""
        return portal.call(self._inner.info())

    def create(self, *, description: str | None = None, copy_from: str | None = None) -> EnvironmentInfo:
        """Create the environment, empty, if it does not exist, and set its description if given. Safe to repeat.

        With `copy_from`, it starts with everything that environment has. Raises `name_taken` if it exists.
        """
        return portal.call(self._inner.create(description=description, copy_from=copy_from))

    def rename(self, name: str) -> Environment:
        """Rename it, and return it under the new name. Its sandboxes, snapshots and API keys follow."""
        return Environment(portal.call(self._inner.rename(name)))

    def remove(self) -> None:
        """Remove the environment and its entries. Raises `in_use` while sandboxes created with it exist."""
        portal.call(self._inner.remove())

    def versions(self, *, before: int | None = None, limit: int | None = None) -> list[EnvironmentVersion]:
        """Return versions, newest first: up to `limit` (default 50), older than `before` if given."""
        return portal.call(self._inner.versions(before=before, limit=limit))

    def diff(self, from_version: int, to_version: int) -> EnvironmentDiff:
        """Return the changes from one version to another, by name. Version 0 is the empty environment."""
        return portal.call(self._inner.diff(from_version, to_version))


class Agents:
    """The coding agents that sandboxes run, and the connection each runs on."""

    def __init__(self, inner: AsyncAgents) -> None:
        self._inner = inner

    def get(self, name: str) -> Agent:
        return portal.call(self._inner.get(name))

    def use(self, name: str, connection: str, *, model: str | Omit | None = OMIT) -> Agent:
        """Run the agent on a connection. Attaches the connection to the default environment if needed."""
        return portal.call(self._inner.use(name, connection, model=model))

    def set(self, name: str, *, connection: str | Omit | None = OMIT, model: str | Omit | None = OMIT) -> Agent:
        """Change the agent's connection or model. Arguments left out stay the same, and None clears one."""
        return portal.call(self._inner.set(name, connection=connection, model=model))

    def models(self, name: str, connection: str | None = None) -> AgentModels:
        """Return the models available to the agent on `connection`, or on its current connection."""
        return portal.call(self._inner.models(name, connection))

    def clear(self, name: str) -> None:
        portal.call(self._inner.clear(name))

    def list(self) -> builtins.list[Agent]:
        return portal.call(self._inner.list())


class Connections:
    """The organization's connections: credentials that sandboxes use without holding the secret.

    No method returns a secret. A sandbox gets a connection at its next start after the connection is
    attached to its environment, and loses it as soon as it is detached.
    """

    def __init__(self, inner: AsyncConnections) -> None:
        self._inner = inner

    def get(self, name: str) -> Connection:
        return portal.call(self._inner.get(name))

    def presets(self) -> list[ConnectionPreset]:
        return portal.call(self._inner.presets())

    def create(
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
        return portal.call(
            self._inner.create(
                name,
                secret,
                preset=preset,
                hosts=hosts,
                header=header,
                format=format,
                variables=variables,
                mcp=mcp,
                attach=attach,
            )
        )

    def update(
        self,
        name: str,
        *,
        secret: str | None = None,
        blocked: bool | None = None,
        repositories: list[str] | None = None,
        permissions: Mapping[str, str] | None = None,
    ) -> Connection:
        """Change a connection. `repositories` and `permissions` apply to a GitHub connection."""
        return portal.call(
            self._inner.update(name, secret=secret, blocked=blocked, repositories=repositories, permissions=permissions)
        )

    def block(self, name: str) -> Connection:
        return portal.call(self._inner.block(name))

    def unblock(self, name: str) -> Connection:
        return portal.call(self._inner.unblock(name))

    def remove(self, name: str) -> None:
        """Remove the connection and its secret. Succeeds if the connection does not exist."""
        portal.call(self._inner.remove(name))

    def attach(self, name: str, environment: str = "default") -> Connection:
        """Attach the connection to an environment. Its sandboxes can use it from their next start."""
        return portal.call(self._inner.attach(name, environment))

    def detach(self, name: str, environment: str = "default") -> None:
        """Detach the connection from an environment. Its sandboxes lose it immediately."""
        portal.call(self._inner.detach(name, environment))

    def attached(self, environment: str = "default") -> list[Connection]:
        return portal.call(self._inner.attached(environment))

    def sign_ins(self) -> list[SignInKind]:
        return portal.call(self._inner.sign_ins())

    def sign_in(self, provider: str, connection: str | None = None) -> SignIn:
        """Start a sign-in to a subscription. The person then opens `url` and enters `code`, or runs `command`."""
        return portal.call(self._inner.sign_in(provider, connection))

    def finish_sign_in(self, id: str, token: str | None = None) -> Connection | SignIn:
        """Continue a sign-in: pass the token for a `token` sign-in, or nothing for a `device` one.

        Returns the pending `SignIn` until the person has entered the code, then the `Connection`.
        """
        return portal.call(self._inner.finish_sign_in(id, token))

    def cancel_sign_in(self, id: str) -> None:
        portal.call(self._inner.cancel_sign_in(id))

    def github_install(self, connection: str = "github") -> GitHubInstall:
        """Return the URL where a person installs the GitHub App, and the `state` GitHub returns with them."""
        return portal.call(self._inner.github_install(connection))

    def github_installed(self, installation_id: int, code: str, state: str) -> Connection:
        """Create the connection from the values GitHub returns after the installation."""
        return portal.call(self._inner.github_installed(installation_id, code, state))

    def repositories(self, name: str) -> list[Repository]:
        """The repositories a GitHub connection's installation can reach."""
        return portal.call(self._inner.repositories(name))

    def list(self) -> builtins.list[Connection]:
        return portal.call(self._inner.list())


class Desktop:
    """The sandbox's desktop: screenshots and input. It starts on first use or when a program opens a window."""

    def __init__(self, inner: AsyncDesktop) -> None:
        self._inner = inner

    def screenshot(self) -> bytes:
        """Return the screen as a PNG."""
        return portal.call(self._inner.screenshot())

    def input(self, *actions: DesktopAction) -> None:
        """Perform actions in order. Returns once the display has processed them all."""
        portal.call(self._inner.input(*actions))

    def click(self, x: int, y: int, *, button: Literal["left", "middle", "right"] = "left", count: int = 1) -> None:
        portal.call(self._inner.click(x, y, button=button, count=count))

    def move(self, x: int, y: int) -> None:
        portal.call(self._inner.move(x, y))

    def drag(
        self, start: tuple[int, int], end: tuple[int, int], button: Literal["left", "middle", "right"] = "left"
    ) -> None:
        """Press at one position and release at another."""
        portal.call(self._inner.drag(start, end, button))

    def key(self, key: str) -> None:
        """Press a key or a combination, such as `enter` or `ctrl+shift+t`."""
        portal.call(self._inner.key(key))

    def scroll(self, dy: int, dx: int = 0) -> None:
        """Scroll by wheel notches. Down and right are positive."""
        portal.call(self._inner.scroll(dy, dx))

    def clipboard(self) -> str:
        """Return the text on the sandbox's clipboard."""
        return portal.call(self._inner.clipboard())

    def set_clipboard(self, text: str) -> None:
        """Put text on the sandbox's clipboard, for the next paste there."""
        portal.call(self._inner.set_clipboard(text))

    def type(self, text: str) -> None:
        """Type text, whatever the keyboard layout."""
        portal.call(self._inner.type(text))


class Sandbox:
    """A sandbox. `box.run(...)` runs a command in it, and its other methods manage it."""

    def __init__(self, inner: AsyncSandbox) -> None:
        self._inner = inner
        self._runner = Runner(inner._runner)
        portal.track(inner._connection)
        self.desktop = Desktop(inner.desktop)
        """The sandbox's desktop: screenshots and input."""
        self.env = Env(inner.env)
        """The sandbox's own variables and secrets. They override its environments' and apply at its next start."""

    def __repr__(self) -> str:
        return f"<Sandbox {self.name} {self.state}>"

    @property
    def name(self) -> str:
        return self._inner.name

    @property
    def health(self) -> Health:
        return self._inner.info.health

    @property
    def operation(self) -> Operation | None:
        return self._inner.info.operation

    @property
    def state(self) -> SandboxState:
        """The state as of the last API call for this sandbox. `refresh()` updates it."""
        return self._inner.state

    @property
    def info(self) -> SandboxInfo:
        return self._inner.info

    @property
    def ssh(self) -> Ssh:
        """The SSH address: `ssh -p <port> <user>@<host>`, with a key added through `add_ssh_key`."""
        return self._inner.ssh

    @property
    def token(self) -> str:
        """The token for the sandbox's private ports. Send it as `Authorization: Bearer`."""
        return self._inner.token

    def refresh(self) -> Sandbox:
        """Fetch the sandbox's current state and a fresh node token."""
        portal.call(self._inner.refresh())
        return self

    def url(self, port: int, *, with_token: bool = False) -> str:
        """Return the HTTPS URL of a port: `https://<name>--<port>.<domain>/`.

        Ports are private unless exposed, and a request to a private port needs the sandbox's token.
        `with_token` adds the token to the URL, for opening in a browser.
        """
        return self._inner.url(port, with_token=with_token)

    def run(
        self,
        command: Template | Argv,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        user: str | None = None,
        stdin: str | bytes | Command | Readable | Iterable[str | bytes] | None = None,
        check: bool | None = None,
        timeout: float | None = None,
        on_stdout: Listener | None = None,
        on_stderr: Listener | None = None,
    ) -> Command:
        """Make a command from a template string or a list of arguments. It runs on `wait()`, `text()` or `lines()`.

        `box.run(t"grep {pattern} {path}")` runs a shell script in which each interpolated value is
        quoted as one word. `box.run(["grep", pattern, path])` runs the program directly. A command
        that fails raises `ExecError` unless `check=False`. `timeout` is in seconds: the command then
        receives TERM, and KILL 5 seconds later. Output listeners run on the SDK's thread.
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
        stdin: str | bytes | Command | Readable | Iterable[str | bytes] | None = None,
        check: bool | None = None,
        timeout: float | None = None,
        on_stdout: Listener | None = None,
        on_stderr: Listener | None = None,
    ) -> Command:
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
    ) -> Runner:
        """Return a runner whose commands have these defaults. A command can override them.

        `app = box.using(cwd="/home/user/app", env={"CI": "1"})`, then `app.run(t"npm test").wait()`.
        """
        return self._runner.using(cwd=cwd, env=env, user=user, check=check, timeout=timeout)

    def spawn(
        self,
        argv: Argv,
        *,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
        user: str | None = None,
        stdin: bool = False,
        on_stdout: Listener | None = None,
        on_stderr: Listener | None = None,
    ) -> Process:
        """Start a process without waiting for it. It keeps running after this program exits."""
        return Process(
            portal.call(
                self._inner.spawn(
                    argv, env=env, cwd=cwd, user=user, stdin=stdin, on_stdout=on_stdout, on_stderr=on_stderr
                )
            )
        )

    def attach(
        self,
        process_id: int,
        from_seq: int = 0,
        *,
        on_stdout: Listener | None = None,
        on_stderr: Listener | None = None,
    ) -> Process:
        """Follow a process started earlier, by its `process_id`, from output number `from_seq` on."""
        return Process(portal.call(self._inner.attach(process_id, from_seq, on_stdout=on_stdout, on_stderr=on_stderr)))

    def write(self, path: str, data: str | bytes, *, mode: int | None = None) -> None:
        """Write a file, creating its directories. `mode` is like `0o644`."""
        portal.call(self._inner.write(path, data, mode=mode))

    def read(self, path: str) -> bytes:
        """Read a file as bytes. Raises `not_found` if it does not exist."""
        return portal.call(self._inner.read(path))

    def read_text(self, path: str) -> str:
        """Read a file as UTF-8 text."""
        return portal.call(self._inner.read_text(path))

    def fork(self, copies: int | list[str] = 1) -> list[Sandbox]:
        """Copy the running sandbox, memory included, as a number of copies or under the given names."""
        return [Sandbox(copy) for copy in portal.call(self._inner.fork(copies))]

    def stop(self) -> Sandbox:
        """Shut down the sandbox. Its disk survives, and the next start boots a new guest."""
        portal.call(self._inner.stop())
        return self

    def start(self) -> Sandbox:
        """Start a stopped sandbox. It receives its current variables and secrets."""
        portal.call(self._inner.start())
        return self

    def resize(self, size: Literal[1, 2, 4, 8], *, restart: bool = False) -> Sandbox:
        """Resize a stopped sandbox, or pass `restart=True` to end processes and restart an active one."""
        portal.call(self._inner.resize(size, restart=restart))
        return self

    def sleep(self) -> Sandbox:
        """Put the running sandbox to sleep now. The next command, file call or request wakes it."""
        portal.call(self._inner.sleep())
        return self

    def metrics(self, *, range: MetricsRange | None = None, metrics: list[MetricKind] | None = None) -> SandboxMetrics:
        """Return the sandbox's CPU, memory, network and disk use. The request does not wake the sandbox."""
        return portal.call(self._inner.metrics(range=range, metrics=metrics))

    def snapshot(self) -> Snapshot:
        """Take a snapshot. Create sandboxes from it with `client.sandbox(name, from_snapshot=snapshot.id)`."""
        return portal.call(self._inner.snapshot())

    def set_egress(self, policy: Egress | EgressParam) -> Sandbox:
        """Set the outbound connections the sandbox can make: `{"mode": "deny"}`, or `allow` with `domains`."""
        portal.call(self._inner.set_egress(policy))
        return self

    def set_spend_cap(self, micros: int | None) -> Sandbox:
        """Set the sandbox's spend cap per calendar month (UTC), in micro-dollars. None removes the cap."""
        portal.call(self._inner.set_spend_cap(micros))
        return self

    def set_idle_timeout(self, seconds: int) -> Sandbox:
        """Set the seconds of inactivity before the sandbox goes to sleep. 0 means it never sleeps."""
        portal.call(self._inner.set_idle_timeout(seconds))
        return self

    def expose(self, port: int, *, raw: bool = False) -> Port:
        """Open a port to anyone and return its public address: HTTPS by default, or TCP and UDP with `raw`."""
        return portal.call(self._inner.expose(port, raw=raw))

    def unexpose(self, port: int) -> None:
        """Stop exposing a port, over HTTPS or raw."""
        portal.call(self._inner.unexpose(port))

    def delete(self) -> None:
        """Delete the sandbox and everything in it. Succeeds if it does not exist."""
        portal.call(self._inner.delete())

    def close(self) -> None:
        """Close the connection to the sandbox. Processes in it keep running."""
        portal.call(self._inner.close())


class Isles:
    """The isles API.

    The API key defaults to `ISLES_API_KEY` and the API URL to `ISLES_API_URL`. Methods are safe to call
    from several threads at once, and their commands share one connection per sandbox.
    """

    def __init__(
        self, api_key: str | None = None, api_url: str | None = None, *, timeout: float | None = DEFAULT_TIMEOUT
    ) -> None:
        self._inner = AsyncIsles(api_key, api_url, timeout=timeout)
        portal.track(self._inner)
        self.api = Control(lambda method, path, body: portal.call(self._inner._request(method, path, body)))
        self.env = Env(self._inner.env)
        """The variables and secrets of the default environment, for sandboxes created without naming one."""
        self.connections = Connections(self._inner.connections)
        self.agents = Agents(self._inner.agents)

    def __repr__(self) -> str:
        return f"<Isles {self.api_url}>"

    @property
    def api_url(self) -> str:
        return self._inner.api_url

    def __enter__(self) -> Isles:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the HTTP connections. Sandboxes and their processes are not affected."""
        portal.call(self._inner.close())

    def sandbox(
        self,
        name: str | None = None,
        *,
        size: Literal[1, 2, 4, 8] | None = None,
        from_snapshot: str | None = None,
        egress: Egress | EgressParam | None = None,
        idle_timeout: int | None = None,
        environment: str | None = None,
    ) -> Sandbox:
        """Return the running sandbox with this name, creating it if it does not exist.

        Repeated calls with the same name return the same sandbox, and the options apply only when it is
        created. Without a name, create a sandbox with a generated name. `size` is in units of 2 vCPUs and
        4 GiB. The default is 1, and 2 is recommended for coding agents. `idle_timeout` is the seconds of
        inactivity before it sleeps. `environment` is the one whose variables, secrets and connections it
        gets, instead of the default environment.
        """
        return Sandbox(
            portal.call(
                self._inner.sandbox(
                    name,
                    size=size,
                    from_snapshot=from_snapshot,
                    egress=egress,
                    idle_timeout=idle_timeout,
                    environment=environment,
                )
            )
        )

    def get(self, name: str) -> Sandbox:
        """Return an existing sandbox. Raises `not_found` if it does not exist."""
        return Sandbox(portal.call(self._inner.get(name)))

    def environment(self, name: str) -> Environment:
        """Return the environment with this name. This makes no request: `create()` creates it."""
        return Environment(self._inner.environment(name))

    def environments(self) -> list[EnvironmentInfo]:
        return portal.call(self._inner.environments())

    def snapshots(self) -> list[Snapshot]:
        return portal.call(self._inner.snapshots())

    def remove_snapshot(self, id: str) -> None:
        """Remove a snapshot. Sandboxes created from it are not affected."""
        portal.call(self._inner.remove_snapshot(id))

    def whoami(self) -> Whoami:
        """Return the organization and the API key in use."""
        return portal.call(self._inner.whoami())

    def usage(self) -> Usage:
        """Return the organization's sandbox and snapshot counts and their limits."""
        return portal.call(self._inner.usage())

    def usage_days(
        self,
        *,
        from_date: str | None = None,
        to_date: str | None = None,
        days: int | None = None,
        time_zone: str | None = None,
        top: int | None = None,
    ) -> UsageDays:
        """Return the organization's usage for each day of a range. See `AsyncIsles.usage_days`."""
        return portal.call(
            self._inner.usage_days(from_date=from_date, to_date=to_date, days=days, time_zone=time_zone, top=top)
        )

    def billing(self) -> Billing:
        """Return the organization's balance, burn rate, spend caps and limits."""
        return portal.call(self._inner.billing())

    def set_billing(
        self, *, spend_cap_micros: int | Omit | None = OMIT, auto_top_up: dict[str, int] | Omit | None = OMIT
    ) -> Billing:
        """Set the monthly spend cap, auto top-up (`below_micros`, `amount_micros`), or both. None turns one off."""
        return portal.call(self._inner.set_billing(spend_cap_micros=spend_cap_micros, auto_top_up=auto_top_up))

    def ledger(self, *, limit: int | None = None, before: int | None = None) -> Ledger:
        """Return payments, credits and charges, newest first. Pass `next_before` as `before` for the next page."""
        return portal.call(self._inner.ledger(limit=limit, before=before))

    def metrics(
        self,
        *,
        range: MetricsRange | None = None,
        metrics: list[MetricKind] | None = None,
        names: list[str] | None = None,
    ) -> Metrics:
        """Return the resource use of every sandbox, or of those in `names`, keyed by name. At most 200 sandboxes."""
        return portal.call(self._inner.metrics(range=range, metrics=metrics, names=names))

    def keys(self) -> list[ApiKey]:
        return portal.call(self._inner.keys())

    def create_key(
        self,
        name: str,
        *,
        permissions: list[Permission],
        sandboxes: list[str] | None = None,
        environments: list[str] | None = None,
        expires_at: datetime | str | None = None,
    ) -> CreatedApiKey:
        """Create an API key. Its `key` field holds the key itself, which the API never shows again."""
        return portal.call(
            self._inner.create_key(
                name, permissions=permissions, sandboxes=sandboxes, environments=environments, expires_at=expires_at
            )
        )

    def revoke_key(self, id: str) -> None:
        """Revoke an API key. It stops working within a few seconds."""
        portal.call(self._inner.revoke_key(id))

    def ssh_keys(self) -> list[SshKey]:
        return portal.call(self._inner.ssh_keys())

    def add_ssh_key(self, public_key: str, name: str | None = None) -> SshKey:
        """Add a public key (a `.pub` file's contents) that can log in to every sandbox of the organization."""
        return portal.call(self._inner.add_ssh_key(public_key, name))

    def remove_ssh_key(self, id: str) -> None:
        """Remove an SSH key. It stops working immediately."""
        portal.call(self._inner.remove_ssh_key(id))

    def iterate(self, *, after: str | None = None, limit: int = 100) -> Generator[Sandbox, None, None]:
        for item in portal.iterate(self._inner.iterate(after=after, limit=limit)):
            yield Sandbox(item)

    def list(self) -> builtins.list[Sandbox]:
        """List all accessible sandboxes in name order."""
        return [Sandbox(box) for box in portal.call(self._inner.list())]


_shared: Isles | None = None


def isle(
    name: str | None = None,
    *,
    size: Literal[1, 2, 4, 8] | None = None,
    from_snapshot: str | None = None,
    egress: Egress | EgressParam | None = None,
    idle_timeout: int | None = None,
    environment: str | None = None,
) -> Sandbox:
    """Return the sandbox with this name, creating it if needed, with the API key in `ISLES_API_KEY`."""
    global _shared
    if _shared is None:
        _shared = Isles()
    return _shared.sandbox(
        name,
        size=size,
        from_snapshot=from_snapshot,
        egress=egress,
        idle_timeout=idle_timeout,
        environment=environment,
    )
