"""A fake API and node for tests: HTTP through httpx.MockTransport, commands over a local WebSocket."""

from __future__ import annotations

import asyncio
import json
import struct
from collections.abc import Callable
from typing import Any

import httpx
from websockets.asyncio.server import Server, ServerConnection, serve

from isles import AsyncIsles


def sandbox_json(name: str = "web", node_url: str = "http://127.0.0.1:9", **extra: Any) -> dict[str, Any]:
    size = extra.get("size", 2)
    info: dict[str, Any] = {
        "name": name,
        "id": f"machine-{name}",
        "state": "running",
        "revision": 1,
        "operation": None,
        "operation_id": None,
        "health": "healthy",
        "inactive_since": None,
        "host": f"{name}.isles.run",
        "url_token": "tok/en",
        "ports": [],
        "ssh": {"host": "ssh.isles.run", "port": 22, "user": name, "host_keys": []},
        "egress": {"mode": "open"},
        "idle_timeout": 0,
        "size": size,
        "vcpus": size,
        "memory_mib": size * 2048,
        "created_at": "2026-01-01T00:00:00Z",
        "environment": "default",
        "spend_cap_micros": None,
        "stopped_for": None,
        "node": {"url": node_url, "token": "node-token", "expires_at": 4_000_000_000},
        "unknown_field": True,
    }
    info.update(extra)
    return info


class Api:
    """Records requests and answers them with `handler`, or a sandbox by default."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response] | None = None, node_url: str = "") -> None:
        self.requests: list[httpx.Request] = []
        self.handler = handler
        self.node_url = node_url
        self.files: dict[str, bytes] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/v1/files":
            path = request.url.params["path"]
            if request.method == "PUT":
                self.files[path] = request.content
                return httpx.Response(200)
            if path in self.files:
                return httpx.Response(200, content=self.files[path])
            return httpx.Response(404, text="no such file\n")
        if self.handler is not None:
            return self.handler(request)
        return httpx.Response(200, json=sandbox_json(node_url=self.node_url or "http://127.0.0.1:9"))

    def body(self, index: int = -1) -> Any:
        content = self.requests[index].content
        return json.loads(content) if content else None


def client(api: Api) -> AsyncIsles:
    transport = httpx.MockTransport(api)
    return AsyncIsles("isl_test", "https://api.test", http_client=httpx.AsyncClient(transport=transport))


class Running:
    def __init__(self, node: Node, number: int) -> None:
        self.node = node
        self.number = number
        self.output: list[tuple[int, int, bytes]] = []
        self.stdin = bytearray()
        self.stdin_closed = asyncio.Event()
        self.signalled: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        self.exit: dict[str, int] | None = None
        self.followers: dict[ServerConnection, int] = {}

    async def emit(self, channel: int, data: bytes) -> None:
        seq = len(self.output) + 1
        self.output.append((seq, channel, data))
        for socket, stream in list(self.followers.items()):
            try:
                await socket.send(struct.pack(">IBQ", stream, channel, seq) + data)
            except Exception:
                self.followers.pop(socket, None)

    async def finish(self, code: int, signal: int = 0) -> None:
        self.exit = {"code": code, "signal": signal}
        for socket, stream in list(self.followers.items()):
            try:
                await socket.send(json.dumps({"ev": "exit", "id": stream, **self.exit}))
            except Exception:
                pass


class Node:
    """Runs a few fake programs: echo, cat, fail, sleep, ticks, sh (prints its script), drop and junk."""

    def __init__(self) -> None:
        self.messages: list[Any] = []
        self.processes: dict[int, Running] = {}
        self.server: Server | None = None
        self.connections = 0
        self.tokens: list[str] = []
        self.tasks: set[asyncio.Future[None]] = set()

    @property
    def url(self) -> str:
        assert self.server is not None
        port = next(iter(self.server.sockets)).getsockname()[1]
        return f"http://127.0.0.1:{port}"

    async def __aenter__(self) -> Node:
        self.server = await serve(self.handle, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *_: object) -> None:
        assert self.server is not None
        self.server.close()
        await self.server.wait_closed()

    async def handle(self, socket: ServerConnection) -> None:
        self.connections += 1
        assert socket.request is not None
        self.tokens.append(socket.request.headers.get("Authorization", ""))
        streams: dict[int, Running] = {}
        try:
            async for message in socket:
                if isinstance(message, bytes):
                    (stream,) = struct.unpack_from(">I", message)
                    self.messages.append(("stdin", stream, message[4:]))
                    streams[stream].stdin += message[4:]
                    continue
                op = json.loads(message)
                self.messages.append(op)
                if op["op"] == "spawn":
                    running = Running(self, len(self.processes) + 1)
                    self.processes[running.number] = running
                    streams[op["id"]] = running
                    if op["argv"][0] == "missing":
                        await socket.send(json.dumps({"ev": "error", "id": op["id"], "message": "no such program"}))
                        continue
                    running.followers[socket] = op["id"]
                    await socket.send(json.dumps({"ev": "started", "id": op["id"], "process": running.number}))
                    self.tasks.add(asyncio.ensure_future(self.program(running, op, socket)))
                elif op["op"] == "attach":
                    running = self.processes[op["process"]]
                    streams[op["id"]] = running
                    await socket.send(json.dumps({"ev": "started", "id": op["id"], "process": running.number}))
                    for seq, channel, data in running.output:
                        if seq >= op["from_seq"]:
                            await socket.send(struct.pack(">IBQ", op["id"], channel, seq) + data)
                    if running.exit is not None:
                        await socket.send(json.dumps({"ev": "exit", "id": op["id"], **running.exit}))
                    else:
                        running.followers[socket] = op["id"]
                elif op["op"] == "signal":
                    running = streams[op["id"]]
                    if not running.signalled.done():
                        running.signalled.set_result(op["signal"])
                elif op["op"] == "close_stdin":
                    streams[op["id"]].stdin_closed.set()
        except Exception:
            pass

    async def program(self, running: Running, op: dict[str, Any], socket: ServerConnection) -> None:
        argv = op["argv"]
        name = argv[0]
        if name == "echo":
            await running.emit(1, (" ".join(argv[1:]) + "\n").encode())
            await running.finish(0)
        elif name == "env":
            await running.emit(1, json.dumps({"env": op["env"], "cwd": op["cwd"], "user": op["user"]}).encode())
            await running.finish(0)
        elif name == "sh":
            await running.emit(1, argv[-1].encode())
            await running.finish(0)
        elif name == "cat":
            await running.stdin_closed.wait()
            await running.emit(1, bytes(running.stdin))
            await running.finish(0)
        elif name == "junk":
            await socket.send("[]")
        elif name == "fail":
            await running.emit(2, b"nope\n")
            await running.finish(3)
        elif name in ("sleep", "ticks", "drop"):
            if name == "ticks":
                for number in range(1, 4):
                    await running.emit(1, f"line {number}\n".encode())
            if name == "drop":
                await running.emit(1, b"before\n")
                await socket.close()
                await asyncio.sleep(0.1)
                await running.emit(1, b"after\n")
                await asyncio.sleep(0.5)
                await running.emit(1, b"later\n")
                await running.finish(0)
                return
            signal = await running.signalled
            await running.finish(-1, signal)
