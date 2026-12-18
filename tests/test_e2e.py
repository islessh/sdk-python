"""Exercise a disposable loopback stack with ISLES_E2E=1 and a dedicated API key."""

from __future__ import annotations

import asyncio
import base64
import os
import secrets
import struct
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx
import pytest

from isles import AsyncIsles, ExecError, Isles, IslesError, Sandbox, quote
from isles.types import Egress, HttpsPort, RawPort

pytestmark = pytest.mark.skipif(os.environ.get("ISLES_E2E") != "1", reason="set ISLES_E2E=1 to run against the API")


@pytest.fixture(scope="module", autouse=True)
def disposable_stack() -> None:
    target = urlsplit(os.environ.get("ISLES_API_URL", ""))
    if (
        os.environ.get("ISLES_DISPOSABLE_STACK") != "1"
        or not os.environ.get("ISLES_API_KEY")
        or target.scheme not in {"http", "https"}
        or target.hostname not in {"127.0.0.1", "localhost", "::1"}
        or target.username is not None
    ):
        pytest.fail("Use ISLES_DISPOSABLE_STACK=1 with a loopback API URL and an isolated API key")


NAME = f"py-sdk-e2e-{secrets.token_hex(4)}"
FORK = f"{NAME}-fork"


def ssh_key() -> str:
    def part(data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + data

    return "ssh-ed25519 " + base64.b64encode(part(b"ssh-ed25519") + part(os.urandom(32))).decode() + f" {NAME}"


def commands(box: Sandbox) -> None:
    assert box.run(["uname", "-s"]).text() == "Linux"
    nasty = 'it\'s "quoted" $(touch /tmp/pwned) ; rm -rf / \n second line'
    assert box.run(["printf", "%s", nasty]).wait().stdout == nasty
    assert box.sh(f"printf %s {quote(nasty)}").wait().stdout == nasty
    if sys.version_info >= (3, 14):
        scope = {"box": box, "nasty": nasty, "words": ["a b", "c"]}
        exec('result = box.run(t"printf %s {nasty}").wait().stdout', scope)
        assert scope["result"] == nasty
        exec("result = box.run(t\"printf '%s,' {words}\").text()", scope)
        assert scope["result"] == "a b,c,"
    assert box.run(["test", "-e", "/tmp/pwned"], check=False).wait().code == 1

    result = box.sh("echo out; echo err >&2; exit 3", check=False).wait()
    assert (result.code, result.stdout, result.stderr, result.ok) == (3, "out\n", "err\n", False)
    with pytest.raises(ExecError) as caught:
        box.sh("echo nope >&2; exit 4").wait()
    assert (caught.value.exit_code, caught.value.stderr) == (4, "nope\n")
    with pytest.raises(IslesError):
        box.run(["/no/such/program"]).wait()

    assert box.sh("echo $A $PWD $(id -u)", env={"A": "1"}, cwd="/tmp", user="root").text() == "1 /tmp 0"
    app = box.using(cwd="/tmp", env={"X": "y"}, check=False)
    assert app.sh("echo $X $Z $PWD", env={"Z": "z"}).text() == "y z /tmp"
    assert app.sh("exit 5").wait().code == 5
    assert box.sh("whoami").text() == "user"

    assert box.run(["tr", "a-z", "A-Z"], stdin="shout").text() == "SHOUT"
    assert box.run(["cat"], stdin=box.sh("seq 1 3")).text() == "1\n2\n3"
    assert box.sh("echo '{\"a\": [1, 2]}'").json() == {"a": [1, 2]}
    lines = box.run(["seq", "1", "200000"]).wait().stdout.splitlines()
    assert (len(lines), lines[-1]) == (200000, "200000")

    started = time.monotonic()
    ticker = box.sh("for i in 1 2 3; do echo line $i; sleep 0.2; done; sleep 100")
    seen = []
    for line in ticker.lines():
        seen.append(line)
        if len(seen) == 3:
            break
    assert seen == ["line 1", "line 2", "line 3"]
    with pytest.raises(ExecError) as caught:
        ticker.wait()
    assert caught.value.signal == 15
    with pytest.raises(ExecError) as caught:
        box.run(["sleep", "100"], timeout=0.5).wait()
    assert caught.value.timed_out
    assert time.monotonic() - started < 10

    process = box.spawn(["sh", "-c", "for i in 1 2 3 4; do echo tick $i; sleep 0.3; done"])
    assert process.process_id > 0
    box.close()
    chunks: list[bytes] = []
    fresh = Isles().get(NAME)
    followed = fresh.attach(process.process_id, 0, on_stdout=chunks.append)
    assert followed.wait().code == 0
    assert b"".join(chunks) == b"tick 1\ntick 2\ntick 3\ntick 4\n"
    fresh.close()


def files(box: Sandbox) -> None:
    data = os.urandom(60000)
    box.write("/work/deep/data.bin", data, mode=0o600)
    assert box.read("/work/deep/data.bin") == data
    assert box.run(["stat", "-c", "%a", "/work/deep/data.bin"]).text() == "600"
    box.write("/work/note.txt", "héllo\n")
    assert box.read_text("/work/note.txt") == "héllo\n"
    with pytest.raises(IslesError) as caught:
        box.read("/no/such/file")
    assert caught.value.code == "not_found"


def ports(box: Sandbox) -> None:
    domain = box.info.host.split(".", 1)[1]
    assert box.url(8123) == f"https://{NAME}--8123.{domain}/"
    server = box.spawn(["python3", "-m", "http.server", "8123"], cwd="/work")
    box.sh("for i in $(seq 100); do curl -sf localhost:8123 >/dev/null && exit 0; sleep 0.1; done; exit 1").wait()
    private = httpx.get(box.url(8123), headers={"authorization": f"Bearer {box.token}"}, timeout=30)
    assert private.status_code == 200
    opened = box.expose(8123)
    assert isinstance(opened, HttpsPort) and opened.url == box.url(8123)
    assert httpx.get(opened.url, timeout=30).status_code == 200
    raw = box.expose(8123, raw=True)
    assert isinstance(raw, RawPort) and raw.address.endswith(f":{raw.public_port}")
    assert httpx.get(f"http://{raw.address}/", timeout=30).status_code == 200
    box.unexpose(8123)
    assert box.info.ports == []
    server.kill()


def settings(box: Sandbox, client: Isles) -> None:
    assert box.set_idle_timeout(600).info.idle_timeout == 600
    assert box.set_spend_cap(10_000_000).info.spend_cap_micros == 10_000_000
    assert box.set_spend_cap(None).info.spend_cap_micros is None
    assert box.set_egress({"mode": "deny"}).info.egress.mode == "deny"
    assert not box.sh("curl -s -m 3 -o /dev/null http://1.1.1.1", check=False).wait().ok
    box.set_egress(Egress(mode="open"))
    assert box.env.set("PY_SDK_WHERE", "here").value == "here"
    assert [entry.name for entry in box.env.list()] == ["PY_SDK_WHERE"]
    box.env.unset("PY_SDK_WHERE")
    assert box.metrics().name == NAME
    assert NAME in client.metrics(names=[NAME]).sandboxes


def lifecycle(box: Sandbox, client: Isles, cleanups: list[Callable[[], None]]) -> None:
    box.write("/work/state.txt", "before fork")
    snapshot = box.snapshot()
    cleanups.append(lambda: client.remove_snapshot(snapshot.id))
    assert any(entry.id == snapshot.id for entry in client.snapshots())
    client.remove_snapshot(snapshot.id)

    pid = box.sh("nohup sleep 100000 >/dev/null 2>&1 & echo $!").text()
    (copy,) = box.fork([FORK])
    copy.run(["kill", "-0", pid]).wait()
    assert copy.read_text("/work/state.txt") == "before fork"
    copy.delete()

    box.write("/dev/shm/transient", "memory")
    box.stop()
    assert box.state == "stopped"
    box.start()
    assert box.state == "running"
    assert box.read_text("/work/state.txt") == "before fork"
    with pytest.raises(IslesError):
        box.read("/dev/shm/transient")
    box.write("/dev/shm/transient", "awake")
    box.sleep()
    assert box.state == "sleeping"
    assert box.read_text("/dev/shm/transient") == "awake"
    assert box.refresh().state == "running"


def desktop(box: Sandbox) -> None:
    assert box.desktop.screenshot()[1:4] == b"PNG"
    box.desktop.set_clipboard("from the python sdk")
    assert box.desktop.clipboard() == "from the python sdk"


def organization(client: Isles, cleanups: list[Callable[[], None]]) -> None:
    staging = client.environment(NAME)
    cleanups.append(staging.remove)
    staging.create(description="python sdk test")
    staging.env.set("A", "1")
    info = staging.info()
    assert info.entries == 1
    assert staging.versions()[0].changes[0].name == "A"
    assert [entry.name for entry in staging.diff(0, info.version).added] == ["A"]
    assert any(entry.name == NAME for entry in client.environments())
    staging.remove()

    client.connections.presets()
    client.connections.sign_ins()
    cleanups.append(lambda: client.connections.remove(NAME))
    made = client.connections.create(
        NAME, "secret", hosts=["example.com"], header="authorization", format="Bearer {secret}", attach=False
    )
    assert made.hosts == ["example.com"]
    assert client.connections.block(NAME).blocked
    assert not client.connections.unblock(NAME).blocked
    assert any(entry.name == NAME for entry in client.connections.list())
    client.connections.remove(NAME)
    agents = client.agents.list()
    if agents:
        assert client.agents.get(agents[0].name).name == agents[0].name

    expires = datetime.now(timezone.utc) + timedelta(hours=1)
    key = client.create_key(NAME, permissions=["sandboxes:read"], sandboxes=[NAME], expires_at=expires)
    cleanups.append(lambda: client.revoke_key(key.id))
    listed = client.keys()
    assert key.key and any(entry.id == key.id for entry in listed)
    assert Isles(key.key).get(NAME).name == NAME
    client.revoke_key(key.id)

    ssh = client.add_ssh_key(ssh_key())
    cleanups.append(lambda: client.remove_ssh_key(ssh.id))
    assert ssh.name == NAME and any(entry.id == ssh.id for entry in client.ssh_keys())
    client.remove_ssh_key(ssh.id)

    assert client.whoami().org
    assert client.usage().sandboxes is not None
    assert client.usage_days(days=2).days
    assert client.billing().currency == "usd"
    client.ledger(limit=2)


async def async_client() -> None:
    async with AsyncIsles() as client:
        box = await client.get(NAME)
        assert await box.run(["echo", "async"]).text() == "async"
        assert [line async for line in box.sh("printf 'a\\nb\\n'").lines()] == ["a", "b"]
        results = await asyncio.gather(*(box.run(["echo", str(number)]).text() for number in range(10)))
        assert results == [str(number) for number in range(10)]
        await box.close()


def errors(client: Isles) -> None:
    with pytest.raises(IslesError) as caught:
        client.get("py-sdk-no-such")
    assert (caught.value.code, caught.value.status) == ("not_found", 404)
    with pytest.raises(IslesError) as caught:
        client.sandbox("Bad_Name")
    assert caught.value.code == "invalid"
    with pytest.raises(IslesError) as caught:
        Isles("isl_wrong").list()
    assert caught.value.status == 401


def test_disposable_stack() -> None:
    client = Isles()
    cleanups: list[Callable[[], None]] = []
    try:
        box = client.sandbox(NAME, idle_timeout=0)
        assert box.state == "running"
        assert client.get(NAME).info.created_at == box.info.created_at
        assert any(entry.name == NAME for entry in client.list())
        commands(box)
        files(box)
        ports(box)
        settings(box, client)
        lifecycle(box, client, cleanups)
        desktop(box)
        organization(client, cleanups)
        asyncio.run(async_client())
        errors(client)
    finally:
        for cleanup in reversed(cleanups):
            try:
                cleanup()
            except IslesError:
                pass
        for name in (FORK, NAME):
            try:
                client.get(name).delete()
            except IslesError as error:
                if error.code != "not_found":
                    raise
