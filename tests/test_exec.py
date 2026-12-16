from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest

from isles import AsyncSandbox, ExecError, Isles, IslesError, Sandbox, quote

from .fake import Api, Node, client


def ops(node: Node, op: str) -> list[Any]:
    return [message for message in node.messages if isinstance(message, dict) and message["op"] == op]


def with_box(test: Callable[[AsyncSandbox, Node], Awaitable[None]]) -> None:
    async def go() -> None:
        async with Node() as node:
            box = await client(Api(node_url=node.url)).get("web")
            try:
                await test(box, node)
            finally:
                await box.close()

    asyncio.run(go())


def test_output_exit_and_frames():
    async def test(box: AsyncSandbox, node: Node) -> None:
        assert await box.run(["echo", "hello", "world"]).text() == "hello world"
        result = await box.run(["fail"], check=False)
        assert (result.code, result.stderr, result.ok) == (3, "nope\n", False)
        with pytest.raises(ExecError) as caught:
            await box.run(["fail"])
        assert (caught.value.code, caught.value.exit_code, caught.value.stderr) == ("command_failed", 3, "nope\n")
        assert str(caught.value) == "fail exited with 3: nope"
        spawn = node.messages[0]
        argv = ["echo", "hello", "world"]
        assert spawn == {"op": "spawn", "id": 1, "argv": argv, "env": {}, "cwd": "", "stdin": False, "user": ""}
        assert node.tokens[0] == "Bearer node-token"

    with_box(test)


def test_shell_forms():
    async def test(box: AsyncSandbox, node: Node) -> None:
        assert await box.sh("ls *.log | wc -l").text() == "ls *.log | wc -l"
        assert await box.sh(f"grep {quote('a b')} x").text() == "grep 'a b' x"
        with pytest.raises(TypeError, match="use sh"):
            box.run("ls")  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            box.run([])

    with_box(test)


def test_options_layer():
    async def test(box: AsyncSandbox, node: Node) -> None:
        app = box.using(cwd="/app", env={"A": "1", "B": "1"}, check=False)
        root = app.using(user="root", env={"B": "2"})
        seen = await root.run(["env"], env={"C": "3"}).json()
        assert seen == {"env": {"A": "1", "B": "2", "C": "3"}, "cwd": "/app", "user": "root"}
        assert (await app.run(["fail"])).code == 3
        with pytest.raises(ExecError):
            await app.run(["fail"], check=True)

    with_box(test)


def test_stdin_from_text_iterables_and_commands():
    async def test(box: AsyncSandbox, node: Node) -> None:
        assert await box.run(["cat"], stdin="shout").text() == "shout"
        assert await box.run(["cat"], stdin=[b"a", "b"]).text() == "ab"
        assert await box.run(["cat"], stdin=box.run(["echo", "piped"])).text() == "piped"
        big = b"x" * (200 << 10)
        assert await box.run(["cat"], stdin=big).bytes() == big
        frames = [message for message in node.messages if isinstance(message, tuple)]
        assert max(len(frame[2]) for frame in frames) == 64 << 10

    with_box(test)


def test_a_failed_input_fails_the_command():
    async def test(box: AsyncSandbox, node: Node) -> None:
        with pytest.raises(ExecError, match="fail exited with 3"):
            await box.run(["cat"], stdin=box.run(["fail"]))

    with_box(test)


def test_lines_stream_and_leaving_early_stops_the_command():
    async def test(box: AsyncSandbox, node: Node) -> None:
        ticker = box.run(["ticks"])
        seen = []
        async for line in ticker.lines():
            seen.append(line)
            if len(seen) == 2:
                break
        assert seen == ["line 1", "line 2"]
        with pytest.raises(ExecError) as caught:
            await ticker
        assert caught.value.signal == 15
        assert [line async for line in box.run(["sh", "-c", "a\r\nb"]).lines()] == ["a", "b"]

    with_box(test)


def test_timeout_stops_the_command():
    async def test(box: AsyncSandbox, node: Node) -> None:
        started = time.monotonic()
        with pytest.raises(ExecError) as caught:
            await box.run(["sleep"], timeout=0.2)
        assert caught.value.timed_out and caught.value.signal == 15
        assert str(caught.value) == "sleep timed out after 0.2 s"
        assert time.monotonic() - started < 2

    with_box(test)


def test_cancelling_the_wait_stops_the_command():
    async def test(box: AsyncSandbox, node: Node) -> None:
        waiting = asyncio.ensure_future(box.run(["sleep"]).wait())
        await asyncio.sleep(0.2)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        await asyncio.sleep(0.1)
        assert {"op": "signal", "id": 1, "signal": 15} in node.messages

    with_box(test)


def test_a_command_runs_once():
    async def test(box: AsyncSandbox, node: Node) -> None:
        command = box.run(["echo", "once"])
        first, second = await asyncio.gather(command.wait(), command.wait())
        assert first == second
        assert await command.text() == "once"
        assert len(ops(node, "spawn")) == 1

    with_box(test)


def test_many_commands_share_one_connection():
    async def test(box: AsyncSandbox, node: Node) -> None:
        results = await asyncio.gather(*(box.run(["echo", str(number)]).text() for number in range(20)))
        assert results == [str(number) for number in range(20)]
        assert node.connections == 1

    with_box(test)


def test_spawn_errors_and_processes():
    async def test(box: AsyncSandbox, node: Node) -> None:
        with pytest.raises(IslesError) as caught:
            await box.run(["missing"])
        assert (caught.value.code, caught.value.message) == ("exec_failed", "no such program")
        chunks: list[bytes] = []
        process = await box.spawn(["cat"], stdin=True, on_stdout=chunks.append)
        await process.write("one\n")
        await process.close_stdin()
        exit = await process.wait()
        assert (exit.code, b"".join(chunks)) == (0, b"one\n")
        sleeper = await box.spawn(["sleep"])
        await sleeper.kill(9)
        assert (await sleeper.wait()).signal == 9

    with_box(test)


def test_an_unreadable_message_fails_the_command():
    async def test(box: AsyncSandbox, node: Node) -> None:
        with pytest.raises(IslesError) as caught:
            await box.run(["junk"])
        assert caught.value.code == "invalid_response"
        with pytest.raises(UnicodeEncodeError):
            await box.run(["echo", "\udc80"])
        assert await box.run(["echo", "again"]).text() == "again"

    with_box(test)


def test_a_dropped_connection_reconnects_and_resumes_output():
    async def test(box: AsyncSandbox, node: Node) -> None:
        assert await box.run(["drop"]).text() == "before\nafter\nlater"
        attach = ops(node, "attach")
        assert attach == [{"op": "attach", "id": 1, "process": 1, "from_seq": 2}]
        assert node.connections == 2

    with_box(test)


def test_an_unrun_command_warns():
    async def test(box: AsyncSandbox, node: Node) -> None:
        with pytest.warns(RuntimeWarning, match="never ran"):
            box.run(["echo", "lost"])

    with_box(test)


def test_sync_commands():
    async def serve(ready: asyncio.Future[str], stop: asyncio.Event) -> None:
        async with Node() as node:
            ready.set_result(node.url)
            await stop.wait()

    loop = asyncio.new_event_loop()
    import threading

    stop = asyncio.Event()
    ready: asyncio.Future[str] = loop.create_future()
    thread = threading.Thread(target=loop.run_until_complete, args=(serve(ready, stop),), daemon=True)
    thread.start()
    while not ready.done():
        time.sleep(0.01)
    api = Api(node_url=ready.result())
    isles = Isles("key", "https://api.test")
    isles._inner._client = httpx.AsyncClient(transport=httpx.MockTransport(api))
    try:
        box: Sandbox = isles.get("web")
        assert box.run(["echo", "hi"]).text() == "hi"
        assert box.run(["fail"], check=False).wait().code == 3
        lines = box.run(["ticks"]).lines()
        assert next(lines) == "line 1"
        lines.close()
        assert box.run(["cat"], stdin=box.run(["echo", "x"])).text() == "x"
        data: Any = box.using(cwd="/w").run(["env"]).json()
        assert json.loads(json.dumps(data))["cwd"] == "/w"
        box.close()
    finally:
        loop.call_soon_threadsafe(stop.set)
        thread.join(5)
