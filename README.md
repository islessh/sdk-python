# isles

Run commands and manage persistent Linux sandboxes from Python 3.10+. Install with `pip install isles` and supply `ISLES_API_KEY` in the process environment.

```python
from isles import Isles

with Isles() as client:
    box = client.sandbox("demo")
    print(box.run(["cat", "/etc/os-release"]).text())
    info = client.api.get_sandbox(name="demo")
    print(info["state"], info["health"], info.get("operation"))
```

`client.sandbox("demo")` creates the sandbox if missing and starts it if necessary. Creation options apply on first use. Omit the name for a fresh sandbox. Use `client.get("demo")` for inspection without starting it, or `client.api.create_named_sandbox(name="demo")` to reject an existing name. Stopping a sandbox discards memory and retains the disk.

Pass an argument array to bypass the shell. On Python 3.14+, template strings like `box.run(t"grep {pattern} {path}")` quote interpolated values. Use `AsyncIsles` with `async with` and `await` for asyncio. Both clients expose the generated HTTP operations as `client.api`.

Use a disposable local stack for the integration tests. Set `ISLES_E2E=1`, `ISLES_DISPOSABLE_STACK=1`, a loopback `ISLES_API_URL` and an isolated key. The suite creates and removes resources.

## Resize a sandbox

Use `box.resize(2)` to resize a stopped sandbox. It stays stopped. To resize a running or sleeping sandbox, save your work and use `box.resize(2, restart=True)`. Restarting ends processes and keeps files on disk. With `AsyncIsles`, use `await box.resize(2, restart=True)`.

Choose size 1, 2, 4 or 8. Each unit provides 2 vCPUs and 4 GiB of memory. Read the result from `box.info.size` and `box.state`.

[Documentation](https://docs.isles.sh) | [MIT](LICENSE)
