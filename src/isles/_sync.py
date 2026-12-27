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
    """A process in a sandbox that `spawn` started or `attach` follows. It keeps running if this program
    exits.

    The `on_stdout` and `on_stderr` functions run on a background thread, where calls to this client raise
    `RuntimeError`.
    """

    def __init__(self, inner: AsyncProcess) -> None:
        self._inner = inner

    def __repr__(self) -> str:
        return f"<Process {self._inner.process_id}>"

    @property
    def process_id(self) -> int:
        """The process's ID in the sandbox. Any program can pass it to `attach` to follow the process. It is
        not the Linux PID.
        """
        return self._inner.process_id

    @property
    def last_seq(self) -> int:
        """The number of the last chunk of output received. To continue after it later, pass `last_seq + 1` to
        `attach` as `from_seq`.
        """
        return self._inner.last_seq

    @property
    def done(self) -> bool:
        """True once the process exited or the SDK stopped following it."""
        return self._inner.done

    def wait(self) -> Exit:
        """Wait for the process to exit, and return its exit status and signal. Raises `IslesError` if the SDK
        can no longer follow it.
        """
        return portal.call(self._inner.wait())

    def write(self, data: str | bytes) -> None:
        """Write to the process's stdin. Only works if the process was started with `stdin=True`."""
        portal.call(self._inner.write(data))

    def close_stdin(self) -> None:
        """Close the process's stdin, so that the process reads end of file."""
        portal.call(self._inner.close_stdin())

    def kill(self, signal: int = 15) -> None:
        """Send a signal to the process and the child processes in its process group: 15 is TERM, 9 is KILL, 2
        is INT.
        """
        portal.call(self._inner.kill(signal))

    def detach(self) -> None:
        """Stop following the process and leave it running in the sandbox. A `wait()` in progress raises
        `IslesError` with code `detached`.
        """
        portal.loop().call_soon_threadsafe(self._inner.detach)


class Command:
    """A command to run in a sandbox. It starts when you first call `wait()`, `text()`, `json()`, `lines()` or
    `bytes()`.

    It runs only once: calling these methods again uses the same result. A command that fails raises
    `ExecError`, unless you made it with `check=False`.
    """

    def __init__(self, inner: AsyncCommand) -> None:
        self._inner = inner

    def __repr__(self) -> str:
        return f"<Command {self._inner.command!r}>"

    @property
    def command(self) -> str:
        """The shell script, or the program and its arguments joined by spaces."""
        return self._inner.command

    def wait(self) -> CommandResult:
        """Run the command if it has not started, and return its exit code, stdout and stderr. Ctrl+C during
        the wait stops the command.
        """
        return portal.call(self._inner.wait())

    def text(self) -> str:
        """Return stdout as text, without the trailing newline. Runs the command if it has not started."""
        return portal.call(self._inner.text())

    def json(self) -> Any:
        """Return stdout parsed as JSON. Runs the command if it has not started."""
        return portal.call(self._inner.json())

    def lines(self) -> Generator[str, None, None]:
        """Yield stdout line by line as each line arrives, without line endings. Starts the command if it has
        not started.

        If you leave the loop early, the command is stopped with TERM. A command that fails raises `ExecError`
        after the last line, unless you made it with `check=False`.
        """
        return portal.iterate(self._inner.lines())

    def kill(self, signal: int = 15) -> None:
        """Send a signal to the command and the child processes in its process group: 15 is TERM, 9 is KILL, 2
        is INT. Raises `not_started` if the command has not started.
        """
        portal.call(self._inner.kill(signal))

    def bytes(self) -> builtins.bytes:
        """Return stdout as bytes, exactly as the command wrote it. Runs the command if it has not started."""
        return portal.call(self._inner.bytes())


class Runner:
    """Runs commands in a sandbox with settings you choose once, such as the working directory. Create one
    with `box.using()`.

    `app = box.using(cwd="/home/user/app")`, then `app.run(["npm", "test"]).wait()` runs `npm test` in that
    directory.
    """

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
        """Make a command that uses the runner's settings, from a template string or a list of arguments. It
        starts when you call `wait()`, `text()`, `json()`, `lines()` or `bytes()` on it.

        `run(t"grep {pattern} {path}")` runs a shell script. The shell reads each inserted value as text,
        never as syntax. A list becomes one word per item. Template strings need Python 3.14 or later.
        `run(["grep", pattern, path])` runs the program directly, without a shell.

        `cwd`, `user`, `check` and `timeout` replace the runner's settings for this command. `env` adds to the
        runner's variables. `timeout` is in seconds.
        """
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
        """Make a command from a shell script in a plain string, which runs exactly as written. It starts when
        you call `wait()`, `text()`, `json()`, `lines()` or `bytes()` on it.

        Put `quote()` around any value you insert, so that the shell cannot run it as code. `cwd`, `user`,
        `check` and `timeout` replace the runner's settings for this command. `env` adds to the runner's
        variables. `timeout` is in seconds.
        """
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
        """Return a new runner with this runner's settings and the ones you pass.

        Variables in `env` are added to this runner's. Every other setting you pass replaces this runner's.
        """
        return Runner(self._inner.using(cwd=cwd, env=env, user=user, check=check, timeout=timeout))


class Env:
    """Variables and secrets that sandboxes get as environment variables.

    `client.env` has those of the `default` environment, which sandboxes use unless you name another one.
    `client.environment("staging").env` has those of `staging`. `box.env` has those you set on one sandbox,
    which replace any with the same name from its environment. A sandbox gets changes at its next start.
    """

    def __init__(self, inner: AsyncEnv) -> None:
        self._inner = inner

    def replace(self, entries: list[EnvInput]) -> list[EnvEntry]:
        """Replace all variables and secrets with `entries`. Any that are not in the list are deleted. A
        secret without a `value` keeps its current one.
        """
        return portal.call(self._inner.replace(entries))

    def set(self, name: str, value: str, *, secret: bool = False) -> EnvEntry:
        """Create or change a variable, or a secret if `secret=True`. The API never returns the value of a secret."""
        return portal.call(self._inner.set(name, value, secret=secret))

    def unset(self, name: str) -> None:
        """Delete a variable or secret. Succeeds if it does not exist."""
        portal.call(self._inner.unset(name))

    def list(self) -> builtins.list[EnvEntry]:
        """List the variables and secrets, sorted by name. The `value` of a secret is None."""
        return portal.call(self._inner.list())


class Environment:
    """A named set of variables and secrets that sandboxes share. Get one with `client.environment(name)`.

    `env` changes its variables and secrets. Each change creates a new version. To create a sandbox in it,
    pass its name as `environment` to `client.sandbox()`.
    """

    def __init__(self, inner: AsyncEnvironment) -> None:
        self._inner = inner
        self.name = inner.name
        self.env = Env(inner.env)

    def info(self) -> EnvironmentInfo:
        """Get the environment's details, such as its description and latest version. Raises `not_found` if it
        does not exist.
        """
        return portal.call(self._inner.info())

    def create(self, *, description: str | None = None, copy_from: str | None = None) -> EnvironmentInfo:
        """Create the environment if it does not exist, and set its description if you pass one. Safe to call
        again.

        With `copy_from`, the new environment starts with everything that one has: variables, secrets,
        connections, agents and GitHub repositories. It then raises `name_taken` if the environment already
        exists.
        """
        return portal.call(self._inner.create(description=description, copy_from=copy_from))

    def rename(self, name: str) -> Environment:
        """Rename the environment, and return it under its new name. This object keeps the old name.

        Its sandboxes, snapshots and the API keys limited to it stay with it.
        """
        return Environment(portal.call(self._inner.rename(name)))

    def remove(self) -> None:
        """Delete the environment with its variables, secrets and versions. Raises `in_use` while sandboxes
        created in it exist.
        """
        portal.call(self._inner.remove())

    def versions(self, *, before: int | None = None, limit: int | None = None) -> list[EnvironmentVersion]:
        """List the environment's versions and what changed in each, newest first.

        Returns up to `limit` versions, 50 by default and at most 200. Pass `before` to get only versions
        older than that number.
        """
        return portal.call(self._inner.versions(before=before, limit=limit))

    def diff(self, from_version: int, to_version: int) -> EnvironmentDiff:
        """Compare two versions. Returns the names of the variables and secrets that were added, changed or
        removed, not their values.

        Version 0 is the empty environment, before anything was set.
        """
        return portal.call(self._inner.diff(from_version, to_version))


class Agents:
    """The coding agents in every sandbox, such as Claude Code, and the connection each one uses to sign in.

    These methods read and change the `default` environment. For another environment, use
    `client.api.environment_agents()` and `client.api.set_environment_agent()`. Sandboxes get new settings at
    their next start.
    """

    def __init__(self, inner: AsyncAgents) -> None:
        self._inner = inner

    def get(self, name: str) -> Agent:
        """Get an agent by name, such as `claude-code`, with the connection and model it uses in the `default`
        environment.
        """
        return portal.call(self._inner.get(name))

    def use(self, name: str, connection: str, *, model: str | Omit | None = OMIT) -> Agent:
        """Turn an agent on in the `default` environment, signed in with `connection`.

        This also attaches the connection to that environment. Raises `not_accepted` if the agent cannot use
        this kind of connection. For `model`, see `set`.
        """
        return portal.call(self._inner.use(name, connection, model=model))

    def set(self, name: str, *, connection: str | Omit | None = OMIT, model: str | Omit | None = OMIT) -> Agent:
        """Change an agent's connection or model in the `default` environment. An argument you leave out stays
        the same.

        `connection=None` turns the agent off, and `model=None` returns to its default model. The model is
        also cleared if the new connection is of another kind, such as a subscription instead of an API key.
        """
        return portal.call(self._inner.set(name, connection=connection, model=model))

    def models(self, name: str, connection: str | None = None) -> AgentModels:
        """List the models an agent can use with `connection`, or with its current connection in the `default`
        environment.

        `listed` is False if the provider did not return a list.
        """
        return portal.call(self._inner.models(name, connection))

    def clear(self, name: str) -> None:
        """Turn an agent off in the `default` environment. Its connection stays attached until you detach it."""
        portal.call(self._inner.clear(name))

    def list(self) -> builtins.list[Agent]:
        """List the agents, with the connection and model each one uses in the `default` environment."""
        return portal.call(self._inner.list())


class Connections:
    """The organization's connections, which let sandboxes use an API key or a subscription without holding
    the real credential.

    Isles stores the credential and adds it to the sandbox's requests. No method returns it. Sandboxes get a
    connection at their next start after you attach it to their environment, and lose it immediately when you
    detach it.
    """

    def __init__(self, inner: AsyncConnections) -> None:
        self._inner = inner

    def get(self, name: str) -> Connection:
        """Get a connection by name. Raises `not_found` if it does not exist."""
        return portal.call(self._inner.get(name))

    def presets(self) -> list[ConnectionPreset]:
        """List the presets, which fill in a provider's hosts, header and variables. Those with a `sign_in` do
        not work with `create`.
        """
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
        """Create a connection from an API key, and attach it to the `default` environment unless you pass
        `attach=False`.

        `secret` is the key. For a common provider, name a `preset`, such as `anthropic`. For any other API,
        set `hosts`, `header` and `format`, which is the header's value with `{secret}` in place of the key,
        such as `Bearer {secret}`. `variables` are the environment variables sandboxes get, where `{url}` is
        the connection's address and `{token}` the sandbox's token.

        For an MCP server, set `mcp` to its full HTTPS URL instead of `hosts` and `variables`. The key is sent
        as a bearer token by default.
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
        """Change a connection. The change applies from the next request.

        `secret` replaces the key, and `blocked=True` refuses every request. `repositories` and `permissions`
        apply only to a GitHub connection. Raises `signed_in` if you pass `secret` for a connection made by
        signing in.
        """
        return portal.call(
            self._inner.update(name, secret=secret, blocked=blocked, repositories=repositories, permissions=permissions)
        )

    def block(self, name: str) -> Connection:
        """Refuse every request that sandboxes send through the connection, until you call `unblock`."""
        return portal.call(self._inner.block(name))

    def unblock(self, name: str) -> Connection:
        """Allow requests through a blocked connection again."""
        return portal.call(self._inner.unblock(name))

    def remove(self, name: str) -> None:
        """Delete the connection and its credential. Sandboxes lose it immediately. Succeeds if it does not exist."""
        portal.call(self._inner.remove(name))

    def attach(self, name: str, environment: str = "default", *, mcp_agents: list[str] | None = None) -> Connection:
        """Attach the connection to an environment. Its sandboxes can use it from their next start. Raises
        `variable_claimed` if the environment already sets one of the connection's environment variables.

        For an MCP server, `mcp_agents` lists the coding agents to configure: `claude-code`, `codex` or
        `opencode`. It replaces the current selection, which starts empty. Omit it to keep the selection, or
        pass `[]` to clear it.
        """
        return portal.call(self._inner.attach(name, environment, mcp_agents=mcp_agents))

    def detach(self, name: str, environment: str = "default") -> None:
        """Detach the connection from an environment. Its sandboxes lose the connection immediately, and
        agents there that use it are turned off.
        """
        portal.call(self._inner.detach(name, environment))

    def attached(self, environment: str = "default") -> list[Connection]:
        """List the connections attached to an environment."""
        return portal.call(self._inner.attached(environment))

    def sign_ins(self) -> list[SignInKind]:
        """List the providers that `sign_in` accepts, such as `chatgpt`."""
        return portal.call(self._inner.sign_ins())

    def sign_in(self, provider: str, connection: str | None = None) -> SignIn:
        """Start signing in to a subscription, with `chatgpt` or `claude` as the `provider`.

        For `chatgpt`, show the person the returned `url` and the `code` to enter there. For `claude`, they
        run the returned `command`, which prints a token. Then call `finish_sign_in`. The connection is named
        after the provider unless you pass `connection`.
        """
        return portal.call(self._inner.sign_in(provider, connection))

    def finish_sign_in(self, id: str, token: str | None = None) -> Connection | SignIn:
        """Finish a sign-in and return its `Connection`.

        If the sign-in returned a `code`, call this every `interval` seconds. It returns a `SignIn` until the
        person has entered the code. If it returned a `command`, pass the token that the command printed as
        `token`.
        """
        return portal.call(self._inner.finish_sign_in(id, token))

    def cancel_sign_in(self, id: str) -> None:
        """Cancel a sign-in that is not finished."""
        portal.call(self._inner.cancel_sign_in(id))

    def github_install(self, connection: str = "github") -> GitHubInstall:
        """Get the URL where an owner of the GitHub account or organization installs the Isles GitHub App. The
        URL works for an hour.

        GitHub then sends them back with the values that `github_installed` needs. If the connection already
        exists, the URL signs them in to GitHub again instead.
        """
        return portal.call(self._inner.github_install(connection))

    def github_installed(self, installation_id: int, code: str, state: str) -> Connection:
        """Create the GitHub connection from the values GitHub sends back after the person opens the
        `github_install` URL.

        Reauthorizing keeps the selected repositories and permissions.
        """
        return portal.call(self._inner.github_installed(installation_id, code, state))

    def repositories(self, name: str) -> list[Repository]:
        """List every repository the Isles GitHub App is installed on.

        `access` is the App's access to repository contents: `read`, `write` or `none`.
        """
        return portal.call(self._inner.repositories(name))

    def list(self) -> builtins.list[Connection]:
        return portal.call(self._inner.list())


class Desktop:
    """Takes screenshots of the sandbox's graphical desktop, and sends it mouse and keyboard input.

    The desktop starts when you first use it or when a program opens a window. Using it wakes a sleeping
    sandbox.
    """

    def __init__(self, inner: AsyncDesktop) -> None:
        self._inner = inner

    def screenshot(self) -> bytes:
        """Take a screenshot of the desktop. Returns a PNG."""
        return portal.call(self._inner.screenshot())

    def input(self, *actions: DesktopAction) -> None:
        """Perform mouse, keyboard and clipboard actions in order, such as
        `{"type": "move", "x": 640, "y": 360}`.

        Returns once the desktop has processed all of them.
        """
        portal.call(self._inner.input(*actions))

    def click(self, x: int, y: int, *, button: Literal["left", "middle", "right"] = "left", count: int = 1) -> None:
        """Click at a position, in pixels from the top left. `count=2` double-clicks."""
        portal.call(self._inner.click(x, y, button=button, count=count))

    def move(self, x: int, y: int) -> None:
        """Move the mouse pointer to a position, in pixels from the top left."""
        portal.call(self._inner.move(x, y))

    def drag(
        self, start: tuple[int, int], end: tuple[int, int], button: Literal["left", "middle", "right"] = "left"
    ) -> None:
        """Press a mouse button at `start`, move to `end` and release it. Both are positions in pixels from
        the top left.
        """
        portal.call(self._inner.drag(start, end, button))

    def key(self, key: str) -> None:
        """Press a key or a key combination, such as `enter` or `ctrl+shift+t`."""
        portal.call(self._inner.key(key))

    def scroll(self, dy: int, dx: int = 0) -> None:
        """Scroll by a number of mouse wheel notches. Positive numbers scroll down and right."""
        portal.call(self._inner.scroll(dy, dx))

    def clipboard(self) -> str:
        """Get the text on the desktop's clipboard."""
        return portal.call(self._inner.clipboard())

    def set_clipboard(self, text: str) -> None:
        """Replace the text on the desktop's clipboard, ready to paste there."""
        portal.call(self._inner.set_clipboard(text))

    def type(self, text: str) -> None:
        """Type text into the window that has focus, whatever the keyboard layout."""
        portal.call(self._inner.type(text))


class Sandbox:
    """A sandbox is a Linux machine that you run commands in. Get one from `isle()` or `client.sandbox()`.

    Use `run` to run a command, `write` and `read` for files, and `url` to open a port. Running a command,
    using a file or sending a request to a port wakes a sleeping sandbox, but not a stopped one.
    """

    def __init__(self, inner: AsyncSandbox) -> None:
        self._inner = inner
        self._runner = Runner(inner._runner)
        portal.track(inner._connection)
        self.desktop = Desktop(inner.desktop)
        """The sandbox's graphical desktop, for screenshots, mouse and keyboard input."""
        self.env = Env(inner.env)
        """Variables and secrets set on this sandbox. They replace those of its environment from its next start."""

    def __repr__(self) -> str:
        return f"<Sandbox {self.name} {self.state}>"

    @property
    def name(self) -> str:
        return self._inner.name

    @property
    def health(self) -> Health:
        """`healthy` when nothing is wrong. `unreachable` means Isles cannot contact the server the sandbox
        runs on. `refresh()` updates it.
        """
        return self._inner.info.health

    @property
    def operation(self) -> Operation | None:
        """The change Isles is making to the sandbox, such as `restore`, or None. `refresh()` updates it."""
        return self._inner.info.operation

    @property
    def state(self) -> SandboxState:
        """`running`, `sleeping` or `stopped`, as of the last API call for this sandbox. `refresh()` updates it."""
        return self._inner.state

    @property
    def info(self) -> SandboxInfo:
        """All details of the sandbox, such as its size and public ports, as of the last API call. `refresh()`
        updates them.
        """
        return self._inner.info

    @property
    def ssh(self) -> Ssh:
        """The host, port and user for SSH: `ssh -p <port> <user>@<host>`. Add your public key with
        `client.add_ssh_key()` first.
        """
        return self._inner.ssh

    @property
    def token(self) -> str:
        """The token for the sandbox's private ports. Send it as `Authorization: Bearer <token>`.

        Raises `forbidden` if the API key does not have the `sandboxes:use` permission.
        """
        return self._inner.token

    def refresh(self) -> Sandbox:
        """Get the sandbox's current details from the API, and return this same object. This does not wake or
        start the sandbox.
        """
        portal.call(self._inner.refresh())
        return self

    def url(self, port: int, *, with_token: bool = False) -> str:
        """Return the HTTPS URL of a port: `https://<name>--<port>.<domain>/`.

        A port is private until you call `expose`, and requests to it need `token`. `with_token=True` adds the
        token to the URL of a private port, so that it opens in a browser.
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
        """Make a command from a template string or a list of arguments. It starts when you call `wait()`,
        `text()`, `json()`, `lines()` or `bytes()` on it.

        `run(t"grep {pattern} {path}")` runs a shell script. The shell reads each inserted value as text,
        never as syntax. A list becomes one word per item. Template strings need Python 3.14 or later.
        `run(["grep", pattern, path])` runs the program directly, without a shell.

        By default the command runs in the home directory of the sandbox's default user. `cwd`, `env` and
        `user` change the working directory, add environment variables and pick another user. `stdin` is the
        command's input: text, bytes, a file opened for reading, an iterable of chunks, or another command,
        whose stdout it reads.

        A command that fails raises `ExecError`, or returns its result if you pass `check=False`. `timeout` is
        in seconds: at the limit the command gets TERM, then KILL 5 seconds later if it is still running.
        `on_stdout` and `on_stderr` get each chunk of output as bytes when it arrives. They run on a
        background thread, where other calls to this client raise `RuntimeError`.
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
        """Make a command from a shell script in a plain string, which runs exactly as written. It starts when
        you call `wait()`, `text()`, `json()`, `lines()` or `bytes()` on it.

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
    ) -> Runner:
        """Return a runner: an object that runs commands in the same sandbox with the settings you give it.

        The settings are the working directory, environment variables, user, time limit in seconds, and
        whether a failed command raises `ExecError`. For example,
        `app = box.using(cwd="/home/user/app", env={"CI": "1"})`, then `app.run(["npm", "test"]).wait()`. A
        setting you pass to a single command replaces the runner's, and `env` adds to it. Commands you run on
        `box` and processes you `spawn` do not use the runner's settings.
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
        """Start a program in the background and return once it has started, without waiting for it to exit.

        It keeps running after this program exits, and the sandbox does not go to sleep until it ends. `argv`
        is the program and its arguments, run without a shell. Pass `stdin=True` to write to it later.
        `on_stdout` and `on_stderr` get each chunk of output as bytes when it arrives. They run on a
        background thread, where other calls to this client raise `RuntimeError`.
        """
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
        """Follow a process that is already in the sandbox, by its `process_id`.

        `from_seq` is the number of the first chunk of output you want. The default, 0, gives all the output
        the sandbox still has, then new output as it arrives.
        """
        return Process(portal.call(self._inner.attach(process_id, from_seq, on_stdout=on_stdout, on_stderr=on_stderr)))

    def write(self, path: str, data: str | bytes, *, mode: int | None = None) -> None:
        """Write a file, replacing it if it exists. Creates missing directories.

        A relative `path` starts in the home directory of the sandbox's default user. `mode` sets the file's
        permissions, such as `0o755`. Without it, an existing file keeps its permissions and a new one gets
        `0o644`.
        """
        portal.call(self._inner.write(path, data, mode=mode))

    def read(self, path: str) -> bytes:
        """Read a file as bytes. Raises `not_found` if it does not exist."""
        return portal.call(self._inner.read(path))

    def read_text(self, path: str) -> str:
        """Read a file as UTF-8 text. Raises `not_found` if it does not exist."""
        return portal.call(self._inner.read_text(path))

    def fork(self, copies: int | list[str] = 1) -> list[Sandbox]:
        """Copy the sandbox, with its memory and running processes. Pass a number of copies, or a list of
        names for them.

        The copies continue from the same point, and this sandbox keeps running. A sleeping sandbox is woken
        first. A stopped one raises `wrong_state`. Each copy has the same size, environment, variables,
        outbound access and public HTTPS ports. Makes at most 64 copies.
        """
        return [Sandbox(copy) for copy in portal.call(self._inner.fork(copies))]

    def stop(self) -> Sandbox:
        """Shut down the sandbox. This ends all processes and discards memory, but keeps files. It stays off
        until you start it.
        """
        portal.call(self._inner.stop())
        return self

    def start(self) -> Sandbox:
        """Start a stopped sandbox, or wake a sleeping one. Returns once it is running.

        A stopped sandbox boots from its disk with the current variables and secrets. Starting a running
        sandbox does nothing.
        """
        portal.call(self._inner.start())
        return self

    def resize(self, size: Literal[1, 2, 4, 8], *, restart: bool = False) -> Sandbox:
        """Change the size to 1, 2, 4 or 8 units. 1 unit is 2 vCPUs and 4 GiB of memory.

        A stopped sandbox stays stopped. A running or sleeping one raises `wrong_state` unless you pass
        `restart=True`, which ends its processes and restarts it with the same files.
        """
        portal.call(self._inner.resize(size, restart=restart))
        return self

    def sleep(self) -> Sandbox:
        """Put the sandbox to sleep now. The next command, file call or request to a port wakes it, and its
        processes continue.
        """
        portal.call(self._inner.sleep())
        return self

    def metrics(self, *, range: MetricsRange | None = None, metrics: list[MetricKind] | None = None) -> SandboxMetrics:
        """Get the sandbox's CPU, memory, network and disk use over time. This does not wake the sandbox or
        keep it awake.

        `range` is the last hour, `1h`, unless you pass `24h`, `7d` or `30d`. `metrics` limits the result to
        some kinds. Add `connections` to it for the traffic through each connection.
        """
        return portal.call(self._inner.metrics(range=range, metrics=metrics))

    def snapshot(self) -> Snapshot:
        """Save a copy of the sandbox. Create new sandboxes from it with
        `client.sandbox(name, from_snapshot=snapshot.id)`.

        The snapshot of a running sandbox includes its memory. The snapshot of a stopped one has only its
        files.
        """
        return portal.call(self._inner.snapshot())

    def set_egress(self, policy: Egress | EgressParam) -> Sandbox:
        """Set which addresses the sandbox can connect to. The change applies immediately.

        Pass `{"mode": "open"}` for all, `{"mode": "deny"}` for none, or
        `{"mode": "allow", "domains": ["github.com"]}` for only the ones you list. `cidrs` lists IP address
        ranges.
        """
        portal.call(self._inner.set_egress(policy))
        return self

    def set_spend_cap(self, micros: int | None) -> Sandbox:
        """Set the most the sandbox can cost in a calendar month (UTC), in micro-dollars: 1,000,000 is $1.
        None removes the cap.

        Isles stops the sandbox when it reaches the cap.
        """
        portal.call(self._inner.set_spend_cap(micros))
        return self

    def set_idle_timeout(self, seconds: int) -> Sandbox:
        """Set how many seconds the sandbox stays running without use before it goes to sleep. 0 turns off
        automatic sleep.
        """
        portal.call(self._inner.set_idle_timeout(seconds))
        return self

    def expose(self, port: int, *, raw: bool = False) -> Port:
        """Make a port public, so that anyone can open it without a token. Returns the port with its public
        address.

        The port is served over HTTPS at its usual URL. For traffic that is not HTTP, pass `raw=True`: the
        port gets its own address for TCP and UDP, which stays the same while the port is public.
        """
        return portal.call(self._inner.expose(port, raw=raw))

    def unexpose(self, port: int) -> None:
        """Make a public port private again. This works for HTTPS and raw ports."""
        portal.call(self._inner.unexpose(port))

    def delete(self) -> None:
        """Delete the sandbox and its files. Snapshots you took of it are kept. Succeeds if the sandbox does
        not exist.
        """
        portal.call(self._inner.delete())

    def close(self) -> None:
        """Close this program's connection to the sandbox. The sandbox and its processes keep running."""
        portal.call(self._inner.close())


class Isles:
    """A client for the Isles API. Use it as `with Isles() as client`.

    It reads the API key from `ISLES_API_KEY` unless you pass `api_key`. `timeout` is how many seconds to wait
    for a response, 300 by default. The API URL comes from `api_url` or `ISLES_API_URL`, and must use https
    unless it is on this computer. You can call its methods from several threads.
    """

    def __init__(
        self, api_key: str | None = None, api_url: str | None = None, *, timeout: float | None = DEFAULT_TIMEOUT
    ) -> None:
        self._inner = AsyncIsles(api_key, api_url, timeout=timeout)
        portal.track(self._inner)
        self.api = Control(lambda method, path, body: portal.call(self._inner._request(method, path, body)))
        self.env = Env(self._inner.env)
        """Variables and secrets of the `default` environment, which sandboxes use unless you name another one."""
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
        """Close the client's HTTP connections. Sandboxes and their processes keep running."""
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
        """Get the sandbox with this name, or create it if it does not exist.

        A stopped sandbox is started. A sleeping one stays asleep until you use it. Without a name, this
        always creates a sandbox and generates its name. Raises `name_taken` if another organization uses the
        name.

        The options apply only when the sandbox is created. `size` is in units, 1 by default: 1 unit is 2
        vCPUs and 4 GiB of memory, and 2 units are recommended for coding agents. `idle_timeout` is how many
        seconds it stays running without use before it goes to sleep, 1800 by default. `environment` names the
        environment whose variables, secrets and connections it gets, instead of `default`. `from_snapshot` is
        the ID of a snapshot to start from. `egress` sets which addresses it can connect to, all by default.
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
        """Get an existing sandbox without starting or waking it. Raises `not_found` if it does not exist."""
        return Sandbox(portal.call(self._inner.get(name)))

    def environment(self, name: str) -> Environment:
        """Return an object for the environment with this name. This makes no request, so the environment may
        not exist: call `create()` on it to create it.
        """
        return Environment(self._inner.environment(name))

    def environments(self) -> list[EnvironmentInfo]:
        return portal.call(self._inner.environments())

    def snapshots(self) -> list[Snapshot]:
        return portal.call(self._inner.snapshots())

    def remove_snapshot(self, id: str) -> None:
        """Delete a snapshot. Sandboxes created from it are not affected."""
        portal.call(self._inner.remove_snapshot(id))

    def whoami(self) -> Whoami:
        """Get the organization and the API key that this client uses."""
        return portal.call(self._inner.whoami())

    def usage(self) -> Usage:
        """Get how many sandboxes, units and snapshots the organization has, and its limits."""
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
        """Get the organization's usage and estimated costs for each day of a range.

        The range includes `from_date` and `to_date`, written as `YYYY-MM-DD`. Without `from_date`, it is the
        `days` days (30 by default) that end on `to_date`, or today. A range can be at most 366 days.
        `time_zone` sets when a day starts, such as `Europe/Paris`, and is UTC by default. Each day lists the
        `top` sandboxes that used the most over the range (10 by default) and adds up the others.
        """
        return portal.call(
            self._inner.usage_days(from_date=from_date, to_date=to_date, days=days, time_zone=time_zone, top=top)
        )

    def billing(self) -> Billing:
        """Get the organization's prepaid balance, hourly cost, spend caps and unit limit."""
        return portal.call(self._inner.billing())

    def set_billing(
        self, *, spend_cap_micros: int | Omit | None = OMIT, auto_top_up: dict[str, int] | Omit | None = OMIT
    ) -> Billing:
        """Set the organization's monthly spend cap, auto top-up, or both. An argument you leave out stays the
        same, and None turns it off.

        Amounts are in micro-dollars: 1,000,000 is $1.
        `auto_top_up={"below_micros": 5_000_000, "amount_micros": 20_000_000}` pays $20 when the balance falls
        below $5.
        """
        return portal.call(self._inner.set_billing(spend_cap_micros=spend_cap_micros, auto_top_up=auto_top_up))

    def ledger(self, *, limit: int | None = None, before: int | None = None) -> Ledger:
        """List the organization's payments, credits and charges, newest first.

        Returns up to `limit` entries, 50 by default and at most 500. For the next page, pass the result's
        `next_before` as `before`.
        """
        return portal.call(self._inner.ledger(limit=limit, before=before))

    def metrics(
        self,
        *,
        range: MetricsRange | None = None,
        metrics: list[MetricKind] | None = None,
        names: list[str] | None = None,
    ) -> Metrics:
        """Get the CPU, memory, network and disk use of your sandboxes over time, keyed by sandbox name.

        `range` is the last hour, `1h`, unless you pass `24h` or `7d`. `metrics` limits the result to some
        kinds. One call covers at most 200 sandboxes: if you have more, pass the ones you want in `names`. For
        `30d` or `connections`, use the `metrics` method of a sandbox.
        """
        return portal.call(self._inner.metrics(range=range, metrics=metrics, names=names))

    def keys(self) -> list[ApiKey]:
        """List the organization's API keys. The result has the first characters of each key in `prefix`,
        never the whole key.
        """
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
        """Create an API key. The new key is in the result's `key` field. Save it, because the API never
        returns it again.

        `sandboxes` and `environments` limit the key to those names. Without `expires_at`, the key never
        expires. A `datetime` without a time zone is read as UTC. Raises `forbidden` if the new key could do
        more, or last longer, than the key that creates it.
        """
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
        """Add an SSH public key, which can then log in to every sandbox of the organization.

        `public_key` is the contents of a `.pub` file. Without a `name`, the key gets the comment at its end
        as its name.
        """
        return portal.call(self._inner.add_ssh_key(public_key, name))

    def remove_ssh_key(self, id: str) -> None:
        """Delete an SSH public key. You can no longer log in with it."""
        portal.call(self._inner.remove_ssh_key(id))

    def iterate(self, *, after: str | None = None, limit: int = 100) -> Generator[Sandbox, None, None]:
        """Yield your sandboxes in name order, getting `limit` of them per request (at most 200).

        Pass a name as `after` to start with the sandbox that follows it.
        """
        for item in portal.iterate(self._inner.iterate(after=after, limit=limit)):
            yield Sandbox(item)

    def list(self) -> builtins.list[Sandbox]:
        """List every sandbox the API key can access, in name order."""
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
    """Get the sandbox with this name, or create it if it does not exist.

    This calls `Isles().sandbox()` with the same options, using one shared client that reads the API key from
    `ISLES_API_KEY`. A stopped sandbox is started. A sleeping one stays asleep until you use it. Without a
    name, it creates a sandbox and generates its name. The options apply only when the sandbox is created.
    """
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
