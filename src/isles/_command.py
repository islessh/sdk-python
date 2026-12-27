from __future__ import annotations

import asyncio
import builtins
import codecs
import json
import warnings
from collections.abc import AsyncIterable, AsyncIterator, Generator, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, TypeAlias

from ._errors import CommandResult, ExecError, IslesError
from ._exec import AsyncProcess, Connection, Listener, consume
from ._shell import Argv, Template, is_template, script

_KILL_AFTER_SECONDS = 5.0
_READ_CHUNK = 64 << 10


class Readable(Protocol):
    def read(self, size: int = ..., /) -> bytes | str: ...


Stdin: TypeAlias = "str | bytes | AsyncCommand | Readable | Iterable[str | bytes] | AsyncIterable[str | bytes]"
"""Input for a command: text, bytes, a file opened for reading, an iterable of chunks, or another command's stdout."""


@dataclass(slots=True)
class Options:
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    user: str | None = None
    check: bool = True
    timeout: float | None = None

    def layer(
        self,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        user: str | None = None,
        check: bool | None = None,
        timeout: float | None = None,
    ) -> Options:
        return replace(
            self,
            cwd=self.cwd if cwd is None else cwd,
            env={**self.env, **(env or {})},
            user=self.user if user is None else user,
            check=self.check if check is None else check,
            timeout=self.timeout if timeout is None else timeout,
        )


def _line(text: str) -> str:
    return text[:-1] if text.endswith("\r") else text


def _encoded(piece: str | bytes | bytearray | memoryview) -> bytes:
    return piece.encode() if isinstance(piece, str) else bytes(piece)


async def _pieces(source: Stdin) -> AsyncIterator[bytes]:
    if isinstance(source, (str, bytes, bytearray, memoryview)):
        yield _encoded(source)
    elif isinstance(source, AsyncCommand):
        async for chunk in source._chunks():
            yield chunk
        await source
    elif hasattr(source, "read"):
        reader: Readable = source  # type: ignore[assignment]
        while piece := await asyncio.to_thread(reader.read, _READ_CHUNK):
            yield _encoded(piece)
    elif isinstance(source, AsyncIterable):
        async for piece in source:
            yield _encoded(piece)
    elif isinstance(source, (list, tuple)):
        for piece in source:
            yield _encoded(piece)
    else:
        iterator = iter(source)
        while (item := await asyncio.to_thread(next, iterator, None)) is not None:
            yield _encoded(item)


class AsyncCommand:
    """A command to run in a sandbox. It starts when you first await it or read its output, and runs only
    once.

    `await command` returns a `CommandResult`. A command that fails raises `ExecError`, unless you made it
    with `check=False`.
    """

    def __init__(
        self,
        connection: Connection,
        argv: list[str],
        label: str,
        options: Options,
        stdin: Stdin | None = None,
        on_stdout: Listener | None = None,
        on_stderr: Listener | None = None,
    ) -> None:
        self._connection = connection
        self._argv = argv
        self._label = label
        self._options = options
        self._stdin = stdin
        self._on_stdout = on_stdout
        self._on_stderr = on_stderr
        self._task: asyncio.Task[CommandResult] | None = None
        self._process: AsyncProcess | None = None
        self._pending_kill: int | None = None
        self._stopped: str | None = None
        self._timed_out = False
        self._grace: asyncio.TimerHandle | None = None
        self._stdout: list[builtins.bytes] = []
        self._ended = False
        self._waiters: list[asyncio.Future[None]] = []
        self._tasks: set[asyncio.Future[Any]] = set()

    def __repr__(self) -> str:
        return f"<AsyncCommand {self._label!r}>"

    def __del__(self) -> None:
        if getattr(self, "_task", True) is None:
            warnings.warn(
                f"command {self._label!r} never ran: await it or call .wait(), .text() or another method that runs it",
                RuntimeWarning,
                stacklevel=2,
            )

    @property
    def command(self) -> str:
        """The shell script, or the program and its arguments joined by spaces."""
        return self._label

    @property
    def process(self) -> AsyncProcess | None:
        """The running process, or None if the command has not started."""
        return self._process

    def __await__(self) -> Generator[Any, None, CommandResult]:
        return self.wait().__await__()

    async def wait(self) -> CommandResult:
        """Run the command if it has not started, and return its exit code, stdout and stderr. Cancelling the
        wait stops the command.
        """
        return await self._start()

    async def text(self) -> str:
        """Return stdout as text, without the trailing newline. Runs the command if it has not started."""
        stdout = (await self).stdout
        if stdout.endswith("\r\n"):
            return stdout[:-2]
        return stdout[:-1] if stdout.endswith("\n") else stdout

    async def json(self) -> Any:
        """Return stdout parsed as JSON. Runs the command if it has not started."""
        return json.loads((await self).stdout)

    async def lines(self) -> AsyncIterator[str]:
        """Yield stdout line by line as each line arrives, without line endings. Starts the command if it has
        not started.

        If you leave the loop early, the command is stopped with TERM. A command that fails raises `ExecError`
        after the last line, unless you made it with `check=False`.
        """
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        rest = ""
        try:
            async for chunk in self._chunks():
                rest += decoder.decode(chunk)
                *complete, rest = rest.split("\n")
                for text in complete:
                    yield _line(text)
            rest += decoder.decode(b"", final=True)
        finally:
            self._abandon()
        if rest:
            yield _line(rest)
        await self

    async def kill(self, signal: int = 15) -> None:
        """Send a signal to the command and the child processes in its process group: 15 is TERM, 9 is KILL, 2
        is INT. Raises `not_started` if the command has not started.
        """
        if self._task is None:
            raise IslesError("not_started", "the command has not started: await it or read its output first")
        await self._kill(signal)

    async def _kill(self, signal: int) -> None:
        if self._ended:
            return
        if self._process is not None:
            await self._process.kill(signal)
        else:
            self._pending_kill = signal

    def _background(self, work: Any) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(consume)

    def _stop(self, reason: str, timed_out: bool = False) -> None:
        if self._ended:
            return
        if self._stopped is None:
            self._stopped = reason
            self._timed_out = timed_out
        self._background(self._kill(15))
        if self._grace is None:
            self._grace = asyncio.get_running_loop().call_later(
                _KILL_AFTER_SECONDS, lambda: self._background(self._kill(9))
            )

    def _wake(self) -> None:
        waiters, self._waiters = self._waiters, []
        for waiter in waiters:
            if not waiter.done():
                waiter.set_result(None)

    def _start(self) -> asyncio.Task[CommandResult]:
        if self._task is None:
            self._task = asyncio.ensure_future(self._run())
            self._task.add_done_callback(consume)
        return self._task

    def _stdout_chunk(self, chunk: builtins.bytes) -> None:
        self._stdout.append(chunk)
        self._wake()
        if self._on_stdout is not None:
            self._on_stdout(chunk)

    async def _run(self) -> CommandResult:
        loop = asyncio.get_running_loop()
        options = self._options
        stderr: list[str] = []
        decoder = codecs.getincrementaldecoder("utf-8")("replace")

        def on_stderr(chunk: builtins.bytes) -> None:
            stderr.append(decoder.decode(chunk))
            if self._on_stderr is not None:
                self._on_stderr(chunk)

        timer = None
        if options.timeout is not None:
            timer = loop.call_later(options.timeout, self._stop, f"timed out after {options.timeout:g} s", True)
        try:
            process = await self._connection.spawn(
                self._argv,
                env=options.env,
                cwd=options.cwd,
                user=options.user,
                stdin=self._stdin is not None,
                on_stdout=self._stdout_chunk,
                on_stderr=on_stderr,
            )
            self._process = process
            if self._pending_kill is not None:
                await process.kill(self._pending_kill)
            fed = asyncio.ensure_future(self._feed(process, self._stdin)) if self._stdin is not None else None
            try:
                exit = await process.wait()
            except asyncio.CancelledError:
                if fed is not None:
                    fed.cancel()
                await asyncio.shield(process.kill(15))
                loop.call_later(
                    _KILL_AFTER_SECONDS, lambda: self._background(process.kill(9)) if not process.done else None
                )
                raise
            failure = await fed if fed is not None else None
            if failure is not None:
                raise failure
            result = CommandResult(
                code=exit.code,
                signal=exit.signal,
                stdout=b"".join(self._stdout).decode("utf-8", "replace"),
                stderr="".join(stderr) + decoder.decode(b"", final=True),
                ok=exit.code == 0 and self._stopped is None,
            )
            if not result.ok and options.check:
                raise ExecError(self._label, result, self._stopped, self._timed_out)
            return result
        finally:
            if timer is not None:
                timer.cancel()
            if self._grace is not None:
                self._grace.cancel()
            self._ended = True
            self._wake()

    def _abandon(self) -> None:
        """Stop a command whose output is no longer read."""
        if self._task is not None and not self._ended:
            self._background(self._kill(15))

    async def _feed(self, process: AsyncProcess, source: Stdin) -> BaseException | None:
        """Write the input to stdin. Returns the input's error, if any. Ends when the process exits."""
        pieces = _pieces(source)
        exited = asyncio.ensure_future(process.wait())
        exited.add_done_callback(consume)
        try:
            while True:
                following = asyncio.ensure_future(anext(pieces))
                following.add_done_callback(consume)
                await asyncio.wait({following, exited}, return_when=asyncio.FIRST_COMPLETED)
                if not following.done():
                    following.cancel()
                    return None
                try:
                    piece = following.result()
                except StopAsyncIteration:
                    return None
                if process.done:
                    return None
                if piece:
                    await process.write(piece)
        except Exception as error:
            return error
        finally:
            exited.cancel()
            if isinstance(source, AsyncCommand):
                source._abandon()
            try:
                await process.close_stdin()
            except Exception:
                pass

    async def _chunks(self) -> AsyncIterator[builtins.bytes]:
        self._start()
        at = 0
        while True:
            while at < len(self._stdout):
                yield self._stdout[at]
                at += 1
            if self._ended:
                return
            waiter = asyncio.get_running_loop().create_future()
            self._waiters.append(waiter)
            await waiter

    async def bytes(self) -> builtins.bytes:
        """Return stdout as bytes, exactly as the command wrote it. Runs the command if it has not started."""
        await self
        return b"".join(self._stdout)


class AsyncRunner:
    """Runs commands in a sandbox with settings you choose once, such as the working directory. Create one
    with `box.using()`.

    `app = box.using(cwd="/home/user/app")`, then `await app.run(["npm", "test"])` runs `npm test` in that
    directory.
    """

    def __init__(self, connection: Connection, options: Options) -> None:
        self._connection = connection
        self._options = options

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
        """Make a command that uses the runner's settings, from a template string or a list of arguments. It
        starts when you await it or read its output.

        `run(t"grep {pattern} {path}")` runs a shell script. The shell reads each inserted value as text,
        never as syntax. A list becomes one word per item. Template strings need Python 3.14 or later.
        `run(["grep", pattern, path])` runs the program directly, without a shell.

        `cwd`, `user`, `check` and `timeout` replace the runner's settings for this command. `env` adds to the
        runner's variables. `timeout` is in seconds.
        """
        if isinstance(command, str):
            raise TypeError(
                "run() takes a t-string or a list of arguments, not a str: use sh() to run a shell script as is"
            )
        if is_template(command):
            source = script(command)  # type: ignore[arg-type]
            argv, label = ["sh", "-c", "--", source], source
        elif isinstance(command, (list, tuple)):
            if not command or not all(isinstance(part, str) for part in command):
                raise TypeError("run() takes a non-empty list of strings")
            argv, label = list(command), " ".join(command)
        else:
            raise TypeError(f"run() takes a t-string or a list of arguments, not {type(command).__name__}")
        options = self._options.layer(cwd, env, user, check, timeout)
        return AsyncCommand(self._connection, argv, label, options, stdin, on_stdout, on_stderr)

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

        Put `quote()` around any value you insert, so that the shell cannot run it as code. `cwd`, `user`,
        `check` and `timeout` replace the runner's settings for this command. `env` adds to the runner's
        variables. `timeout` is in seconds.
        """
        if not isinstance(script, str):
            raise TypeError(f"sh() takes a str, not {type(script).__name__}")
        options = self._options.layer(cwd, env, user, check, timeout)
        return AsyncCommand(self._connection, ["sh", "-c", "--", script], script, options, stdin, on_stdout, on_stderr)

    def using(
        self,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        user: str | None = None,
        check: bool | None = None,
        timeout: float | None = None,
    ) -> AsyncRunner:
        """Return a new runner with this runner's settings and the ones you pass.

        Variables in `env` are added to this runner's. Every other setting you pass replaces this runner's.
        """
        return AsyncRunner(self._connection, self._options.layer(cwd, env, user, check, timeout))
