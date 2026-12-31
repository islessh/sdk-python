# Isles Python SDK

Run code in [Isles](https://isles.sh) sandboxes: Linux machines with their own disk, memory and URLs that sleep when idle.

[Docs](https://docs.isles.sh) · [Quickstart](https://docs.isles.sh/quickstart) · [SDK reference](https://docs.isles.sh/reference/python/)

## Install

```sh
pip install isles
```

Requires Python 3.10+.

## Quickstart

Create an API key in the [dashboard](https://app.isles.sh) and set it as `ISLES_API_KEY`.

```python
from isles import isle

box = isle()

box.write("/home/user/hello.py", "print('Hello from Isles')")
print(box.run(["python3", "hello.py"]).text())

box.delete()
```

To reuse a sandbox, give it a name. `isle("acme-dev")` returns the existing sandbox or creates it. Names are globally unique.

```python
box = isle("acme-dev", size=4, idle_timeout=900)
```

## Run commands

A command starts when you call `.wait()`, `.text()`, `.json()` or `.lines()` on it. Pass a list to run a program directly:

```python
box.run(["git", "commit", "-m", "it's done"]).wait()
```

On Python 3.14+, template strings run in a shell with their values quoted: `box.run(t"grep {pattern} *.log")`.

Stream the output line by line:

```python
for line in box.run(["npm", "test"]).lines():
    print(line)
```

A non-zero exit code raises `ExecError`. Use `check=False` to check it yourself:

```python
result = box.run(["npm", "test"], check=False).wait()
print(result.code, result.stderr)
```

## Serve a web app

```python
box.spawn(["python3", "-m", "http.server", "8080"])
print(box.url(8080, with_token=True))
```

Ports are private, and the token in the URL grants access to them. `box.expose(8080)` makes a port public.

## Snapshots

```python
snapshot = box.snapshot()
copy = isle(from_snapshot=snapshot.id)
```

## Use the client

`isle()` reads `ISLES_API_KEY`. To pass a key, or to manage environments, connections and billing, create a client:

```python
import os
from isles import Isles

client = Isles(api_key=os.environ["ACME_ISLES_KEY"])
boxes = client.list()
```

`client.api` has a method for every endpoint of the [HTTP API](https://docs.isles.sh/reference/api/).

## Async

`AsyncIsles` has the same methods for asyncio:

```python
import asyncio
from isles import AsyncIsles


async def main() -> None:
    async with AsyncIsles() as client:
        box = await client.sandbox()
        print(await box.run(["uname", "-a"]).text())
        await box.delete()


asyncio.run(main())
```

## More

- [Run commands](https://docs.isles.sh/sandboxes/commands)
- [Give each user a sandbox](https://docs.isles.sh/guides/sandbox-per-user)
- [Run untrusted code from an agent](https://docs.isles.sh/guides/untrusted-code)
- [Errors](https://docs.isles.sh/errors)

## License

[MIT](https://github.com/islessh/sdk-python/blob/main/LICENSE)
