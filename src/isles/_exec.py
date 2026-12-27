"""Processes in a sandbox, over one WebSocket to the sandbox's node.

The connection carries any number of processes at once. Processes belong to the
sandbox, not to the connection: if the connection drops, they keep running, and
the connection reconnects and picks their output up where it stopped.
"""

from __future__ import annotations

import asyncio
import json
import struct
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, WebSocketException
from websockets.frames import CloseCode

from ._errors import IslesError
from ._version import __version__
from .types import Exit, NodeAccess

Access = Callable[[bool], Awaitable[NodeAccess]]
Listener = Callable[[bytes], None]

_STDOUT = 1
_HEADER = struct.Struct(">IBQ")
_STREAM = struct.Struct(">I")
_RECONNECT_TRIES = 5
_IDLE_SECONDS = 0.1
_STDIN_CHUNK = 64 << 10
"""The node refuses messages over 1 MiB."""
_MAX_MESSAGE = 1 << 20
"""The node sends output in chunks far smaller than this."""


class _Connect(connect):
    def process_redirect(self, exc: Exception) -> Exception | str:
        # A node does not redirect, and the token must not follow one to another host.
        return exc


def consume(future: asyncio.Future[Any]) -> None:
    if not future.cancelled():
        future.exception()


class AsyncProcess:
    """A process in a sandbox that `spawn` started or `attach` follows. It keeps running if this program exits."""

    process_id: int
    """The process's ID in the sandbox. Any program can pass it to `attach` to follow the process."""
    last_seq: int
    """The number of the last chunk of output received. To continue after it later, pass `last_seq + 1` to `attach`."""

    def __init__(self, connection: Connection, stream: int, on_stdout: Listener | None, on_stderr: Listener | None):
        loop = asyncio.get_running_loop()
        self.process_id = 0
        self.last_seq = -1
        self._connection = connection
        self._stream = stream
        self._on_stdout = on_stdout
        self._on_stderr = on_stderr
        self._exit: asyncio.Future[Exit] = loop.create_future()
        self._exit.add_done_callback(consume)
        self._started: asyncio.Future[None] = loop.create_future()
        self._done = False

    def __repr__(self) -> str:
        return f"<AsyncProcess {self.process_id}>"

    @property
    def done(self) -> bool:
        """True once the process exited or the SDK stopped following it."""
        return self._done

    async def wait(self) -> Exit:
        """Wait for the process to exit, and return its exit status and signal. Raises `IslesError` if the SDK
        can no longer follow it.
        """
        return await asyncio.shield(self._exit)

    async def write(self, data: str | bytes) -> None:
        """Write to the process's stdin. Only works if the process was started with `stdin=True`."""
        payload = data.encode() if isinstance(data, str) else bytes(data)
        header = _STREAM.pack(self._stream)
        for at in range(0, len(payload), _STDIN_CHUNK):
            await self._connection._send(header + payload[at : at + _STDIN_CHUNK])

    async def close_stdin(self) -> None:
        """Close the process's stdin, so that the process reads end of file."""
        await self._connection._send(json.dumps({"op": "close_stdin", "id": self._stream}))

    async def kill(self, signal: int = 15) -> None:
        """Send a signal to the process and the child processes in its process group: 15 is TERM, 9 is KILL, 2
        is INT.
        """
        await self._connection._send(json.dumps({"op": "signal", "id": self._stream, "signal": signal}))

    def detach(self) -> None:
        """Stop following the process and leave it running in the sandbox. A `wait()` in progress raises
        `IslesError` with code `detached`.
        """
        self._connection._forget(self, IslesError("detached", "detached from the process"))

    def _output(self, channel: int, chunk: bytes) -> None:
        listener = self._on_stdout if channel == _STDOUT else self._on_stderr
        if listener is None:
            return
        try:
            listener(chunk)
        except Exception as error:
            asyncio.get_running_loop().call_exception_handler(
                {"message": "an output listener raised an exception", "exception": error}
            )


class Connection:
    def __init__(self, access: Access) -> None:
        self._access = access
        self._socket: ClientConnection | None = None
        self._opening: asyncio.Future[ClientConnection] | None = None
        self._processes: dict[int, AsyncProcess] = {}
        self._next_stream = 1
        self._idle: asyncio.TimerHandle | None = None
        self._closed = False
        self._tasks: set[asyncio.Future[Any]] = set()

    async def spawn(
        self,
        argv: list[str],
        *,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
        user: str | None = None,
        stdin: bool = False,
        on_stdout: Listener | None = None,
        on_stderr: Listener | None = None,
    ) -> AsyncProcess:
        def message(stream: int) -> dict[str, Any]:
            return {
                "op": "spawn",
                "id": stream,
                "argv": argv,
                "env": dict(env or {}),
                "cwd": cwd or "",
                "stdin": stdin,
                "user": user or "",
            }

        return await self._begin(on_stdout, on_stderr, message)

    async def attach(
        self,
        process_id: int,
        from_seq: int = 0,
        *,
        on_stdout: Listener | None = None,
        on_stderr: Listener | None = None,
    ) -> AsyncProcess:
        def message(stream: int) -> dict[str, Any]:
            return {"op": "attach", "id": stream, "process": process_id, "from_seq": from_seq}

        return await self._begin(on_stdout, on_stderr, message, from_seq)

    async def _begin(
        self,
        on_stdout: Listener | None,
        on_stderr: Listener | None,
        message: Callable[[int], dict[str, Any]],
        cursor: int = 0,
    ) -> AsyncProcess:
        process = AsyncProcess(self, self._next_stream, on_stdout, on_stderr)
        process.last_seq = cursor - 1
        self._next_stream += 1
        request = json.dumps(message(process._stream), ensure_ascii=False)
        # Text that is not valid Unicode fails here: the node could not read it.
        request.encode()
        self._processes[process._stream] = process
        if self._idle is not None:
            self._idle.cancel()
        try:
            socket = await self._open()
            await socket.send(request)
            waiting: list[asyncio.Future[Any]] = [process._started, process._exit]
            await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            # The node may still start it: stop it there too.
            await asyncio.shield(self._send(json.dumps({"op": "signal", "id": process._stream, "signal": 15})))
            self._forget(process, IslesError("cancelled", "the spawn was cancelled"))
            raise
        except (ConnectionClosed, OSError) as error:
            self._forget(process, IslesError("unreachable", f"lost the connection to the sandbox's node: {error}"))
        except Exception as error:
            self._forget(process, error)
        if not process._started.done() and process._exit.done():
            await process._exit
        return process

    async def _send(self, data: str | bytes) -> None:
        socket = self._socket
        if socket is None:
            return
        try:
            await socket.send(data)
        except ConnectionClosed:
            pass

    def _forget(self, process: AsyncProcess, error: BaseException | None = None) -> None:
        if process._done:
            return
        process._done = True
        if error is not None and not process._exit.done():
            process._exit.set_exception(error)
        self._processes.pop(process._stream, None)
        if not self._processes:
            if self._idle is not None:
                self._idle.cancel()
            self._idle = asyncio.get_running_loop().call_later(_IDLE_SECONDS, self._shut)

    def _fail(self, error: IslesError) -> None:
        for process in list(self._processes.values()):
            self._forget(process, error)

    def reset(self) -> None:
        """Drop the socket and the processes without closing anything, in a child process after a fork."""
        self._socket = None
        self._opening = None
        self._processes = {}
        self._idle = None
        self._tasks = set()

    async def close(self) -> None:
        """Close the connection. Processes keep running in the sandbox."""
        self._closed = True
        self._fail(IslesError("closed", "the connection is closed"))
        socket = self._shut()
        if socket is not None:
            await socket.close()

    def _shut(self) -> ClientConnection | None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        if self._processes:
            return None
        socket = self._socket
        self._socket = None
        self._opening = None
        if socket is not None:
            self._background(socket.close())
        return socket

    def _background(self, work: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(consume)

    async def _open(self) -> ClientConnection:
        self._closed = False
        if self._opening is None:
            self._opening = asyncio.ensure_future(self._connect())
            self._opening.add_done_callback(consume)
        opening = self._opening
        try:
            return await asyncio.shield(opening)
        except BaseException:
            if opening.done() and self._opening is opening:
                self._opening = None
            raise

    async def _connect(self) -> ClientConnection:
        last: IslesError | None = None
        for attempt in range(2):
            # The second attempt asks for a fresh token, in case the first was stale.
            access = await self._access(attempt > 0)
            try:
                socket = await _Connect(
                    "ws" + access.url.removeprefix("http") + "/v1/exec",
                    additional_headers={"Authorization": f"Bearer {access.token}"},
                    max_size=_MAX_MESSAGE,
                    compression=None,
                    open_timeout=30,
                    user_agent_header=f"isles-python/{__version__}",
                )
            except (OSError, WebSocketException, TimeoutError) as error:
                last = IslesError("unreachable", f"could not connect to the sandbox's node: {error}")
                continue
            self._socket = socket
            self._background(self._read(socket))
            return socket
        assert last is not None
        raise last

    async def _read(self, socket: ClientConnection) -> None:
        try:
            async for message in socket:
                self._receive(message)
        except ConnectionClosed as closed:
            unreadable = closed.sent is not None and closed.sent.code == CloseCode.MESSAGE_TOO_BIG
        except (ValueError, TypeError):
            unreadable = True
        else:
            unreadable = False
        if self._socket is not socket:
            return
        self._socket = None
        self._opening = None
        if unreadable:
            # Reconnecting would only receive the same message again.
            self._background(socket.close())
            self._fail(IslesError("invalid_response", "the sandbox's node sent a message the SDK cannot read"))
        elif not self._closed and self._processes:
            await self._reconnect()

    def _receive(self, message: str | bytes) -> None:
        if isinstance(message, str):
            event = json.loads(message)
            if not isinstance(event, dict):
                raise ValueError("not an event")
            process = self._processes.get(event.get("id", 0))
            if process is None:
                return
            kind = event.get("ev")
            if kind == "started":
                process.process_id = event.get("process") or 0
                if not process._started.done():
                    process._started.set_result(None)
            elif kind == "exit":
                if not process._exit.done():
                    process._exit.set_result(Exit(code=event.get("code", 0), signal=event.get("signal", 0)))
                self._forget(process)
            elif kind == "error":
                text = event.get("message") or "the node could not run the process"
                self._forget(process, IslesError(event.get("code") or "exec_failed", text))
            return
        if len(message) < _HEADER.size:
            raise ValueError("truncated event")
        stream, channel, seq = _HEADER.unpack_from(message)
        process = self._processes.get(stream)
        if process is None:
            return
        if seq <= process.last_seq:
            return
        process.last_seq = seq
        process._output(channel, message[_HEADER.size :])

    async def _reconnect(self) -> None:
        """Connect again after the connection drops, and follow the running processes again."""
        failure: BaseException | None = None
        for attempt in range(_RECONNECT_TRIES):
            await asyncio.sleep(0.2 * 2**attempt)
            if self._closed:
                return
            try:
                fresh = await self._open()
                for process in list(self._processes.values()):
                    if process.process_id:
                        attach = {
                            "op": "attach",
                            "id": process._stream,
                            "process": process.process_id,
                            "from_seq": process.last_seq + 1,
                        }
                        await fresh.send(json.dumps(attach))
                    else:
                        # It was never confirmed as started, so it cannot be found again.
                        error = IslesError("unreachable", "the connection dropped while the process was starting")
                        self._forget(process, error)
                return
            except (IslesError, ConnectionClosed, OSError) as error:
                failure = error
        lost = (
            failure
            if isinstance(failure, IslesError)
            else IslesError("unreachable", "lost the connection to the sandbox's node")
        )
        self._fail(lost)
