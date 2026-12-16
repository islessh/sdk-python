# isles

Python SDK for [isles](https://isles.sh) sandboxes. Python 3.10 or later.

## Install

```sh
pip install isles
```

## Example

Set `ISLES_API_KEY` to an API key, then:

```python
from isles import Isles

client = Isles()
box = client.sandbox("demo")
print(box.run(["uname", "-a"]).text())

box.spawn(["python3", "-m", "http.server", "8080"])
box.expose(8080)
print(box.url(8080))
```

`client.sandbox("demo")` returns the sandbox named `demo` and creates it if it does not exist.

On Python 3.14, template strings quote each value, so the shell never reads one as syntax: `box.run(t"grep {pattern} {path}")`.
`AsyncIsles` has the same methods for `asyncio`.

## Docs

https://docs.isles.sh

## License

MIT
