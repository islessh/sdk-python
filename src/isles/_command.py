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
    """A command in a sandbox. It starts when it is first awaited or its output is first read, and runs once.

    `await command` and `await command.wait()` return a `CommandResult`. A command that fails raises
    `ExecError` unless it was made with `check=False`.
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
        """The script, or the arguments joined by spaces."""
        return self._label

    @property
    def process(self) -> AsyncProcess | None:
        """The running process, once the command has started."""
        return self._process

    def __await__(self) -> Generator[Any, None, CommandResult]:
        return self.wait().__await__()

    async def wait(self) -> CommandResult:
        """Run the command if it has not started, and wait for its result. Cancelling the wait stops the command."""
        return await self._start()

    async def text(self) -> str:
        """Stdout as text, without the trailing newline."""
        stdout = (await self).stdout
        if stdout.endswith("\r\n"):
            return stdout[:-2]
        return stdout[:-1] if stdout.endswith("\n") else stdout

    async def json(self) -> Any:
        """Stdout parsed as JSON."""
        return json.loads((await self).stdout)

    async def lines(self) -> AsyncIterator[str]:
        """Stdout line by line as the lines arrive, without line endings.

        Leaving the loop early stops the command with TERM. A failed command raises `ExecError`
        after the last line, unless it was made with `check=False`.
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
        """Send a signal to the command's process group: 15 is TERM, 9 is KILL, 2 is INT."""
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
        """Stdout as bytes, exactly as the command wrote them."""
        await self
        return b"".join(self._stdout)


class AsyncRunner:
    """Runs commands with default options. `box.using(...)` returns one."""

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
        """Make a command from a template string or a list of arguments. It runs when awaited or read.

        With a template string, `t"grep {pattern} {path}"`, the command is a shell script. The shell
        reads each interpolated value as text, never as syntax: a value becomes one quoted word, or is
        escaped for the quotes it is written inside. With a list, the program runs directly with exactly
        those arguments. `cwd`, `env`, `user`, `check` and `timeout` (seconds) override the runner's.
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
        """Make a command from a shell script, used as is. Quote any value in it with `quote()`."""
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
        """Return a runner that adds these defaults to this one's. Environment variables merge, the rest replace."""
        return AsyncRunner(self._connection, self._options.layer(cwd, env, user, check, timeout))
