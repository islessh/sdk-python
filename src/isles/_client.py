from __future__ import annotations

import builtins
import os
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from types import TracebackType
from typing import Any, Literal

import httpx

from ._decode import load
from ._errors import IslesError
from ._resources import (
    OMIT,
    AsyncAgents,
    AsyncConnections,
    AsyncEnv,
    AsyncEnvironment,
    Omit,
    given,
    path_part,
    present,
    require_https,
)
from ._sandbox import AsyncSandbox, check_size, egress_body, metrics_params
from ._version import __version__
from .control import AsyncControl
from .types import (
    ApiKey,
    Billing,
    CreatedApiKey,
    Egress,
    EgressParam,
    EnvironmentInfo,
    Ledger,
    MetricKind,
    Metrics,
    MetricsRange,
    Permission,
    SandboxInfo,
    Snapshot,
    SshKey,
    Usage,
    UsageDays,
    Whoami,
)

DEFAULT_API_URL = "https://api.isles.sh"
DEFAULT_TIMEOUT = 300.0


def _env(name: str) -> str | None:
    return os.environ.get(name) or None


class AsyncIsles:
    """A client for the Isles API, with async methods. Use it as `async with AsyncIsles() as client`.

    It reads the API key from `ISLES_API_KEY` unless you pass `api_key`. `timeout` is how many seconds to wait
    for a response, 300 by default. The API URL comes from `api_url` or `ISLES_API_URL`, and must use https
    unless it is on this computer. To use a proxy or your own time limits, pass an `httpx.AsyncClient` as
    `http_client`. `timeout` does not apply to it, and `close()` does not close it.
    """

    def __init__(
        self,
        api_key: str | None = None,
        api_url: str | None = None,
        *,
        timeout: float | None = DEFAULT_TIMEOUT,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key or _env("ISLES_API_KEY") or ""
        self.api_url = require_https((api_url or _env("ISLES_API_URL") or DEFAULT_API_URL).rstrip("/"), "the API URL")
        self._timeout = timeout
        self._client = http_client
        self.api = AsyncControl(self._request)
        self._own_client = http_client is None
        self.env = AsyncEnv(self, lambda: "/v1/environments/default/env")
        """Variables and secrets of the `default` environment, which sandboxes use unless you name another one."""
        self.connections = AsyncConnections(self)
        self.agents = AsyncAgents(self)

    def __repr__(self) -> str:
        return f"<AsyncIsles {self.api_url}>"

    async def __aenter__(self) -> AsyncIsles:
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        await self.close()

    async def close(self) -> None:
        """Close the client's HTTP connections. Sandboxes and their processes keep running."""
        if self._client is not None and self._own_client:
            await self._client.aclose()
            self._client = None

    def reset(self) -> None:
        """Forget the HTTP connections without closing them. Call this in a child process after `os.fork()`,
        because the connections belong to the parent process.
        """
        if self._own_client:
            self._client = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout, connect=30.0),
                headers={"user-agent": f"isles-python/{__version__}"},
            )
        return self._client

    async def _request(self, method: str, path: str, body: Any = None, *, params: dict[str, Any] | None = None) -> Any:
        if not self._api_key:
            raise IslesError("unauthorized", "no API key: set ISLES_API_KEY or pass api_key")
        try:
            response = await self._http().request(
                method,
                self.api_url + path,
                json=body,
                params=params or None,
                headers={"authorization": f"Bearer {self._api_key}"},
                follow_redirects=False,
            )
        except httpx.TransportError as error:
            raise IslesError(
                "unreachable", f"could not reach {self.api_url}: {error or type(error).__name__}"
            ) from error
        text = response.text
        try:
            data = response.json() if text else {}
        except ValueError:
            data = None
        if not response.is_success:
            detail = data.get("error") if isinstance(data, dict) else None
            code = detail.get("code") if isinstance(detail, dict) else None
            message = detail.get("message") if isinstance(detail, dict) else None
            raise IslesError(
                code or "http_error",
                message or text.strip() or response.reason_phrase,
                response.status_code,
                request_id=detail.get("request_id") if isinstance(detail, dict) else None,
                retry_after=detail.get("retry_after") if isinstance(detail, dict) else None,
                units_limit=detail.get("units_limit") if isinstance(detail, dict) else None,
            )
        if data is None:
            raise IslesError("invalid_response", "expected a JSON response", response.status_code)
        return data

    async def sandbox(
        self,
        name: str | None = None,
        *,
        size: Literal[1, 2, 4, 8] | None = None,
        from_snapshot: str | None = None,
        egress: Egress | EgressParam | None = None,
        idle_timeout: int | None = None,
        environment: str | None = None,
    ) -> AsyncSandbox:
        """Get the sandbox with this name, or create it if it does not exist.

        A stopped sandbox is started. A sleeping one stays asleep until you use it. Without a name, this
        always creates a sandbox and generates its name. Raises `name_taken` if another organization uses the
        name.

        The options apply only when the sandbox is created. `size` defaults to 2 units. Each unit
        gives you 1 vCPU and 2 GiB of memory. Use 4 units for coding agents. `idle_timeout` is how many
        seconds it stays running without use before it goes to sleep, 1800 by default. `environment` names the
        environment whose variables, secrets and connections it gets, instead of `default`. `from_snapshot` is
        the ID of a snapshot to start from. `egress` sets which addresses it can connect to, all by default.
        """
        if size is not None:
            check_size(size)
        body = present(
            {
                "size": size,
                "from_snapshot": from_snapshot,
                "egress": None if egress is None else egress_body(egress),
                "idle_timeout": idle_timeout,
                "environment": environment,
            }
        )
        if name is None:
            data = await self._request("POST", "/v1/sandboxes", body)
        else:
            data = await self._request("PUT", f"/v1/sandboxes/{path_part(name)}", body)
        return await AsyncSandbox(self, load(SandboxInfo, data))._started()

    async def get(self, name: str) -> AsyncSandbox:
        """Get an existing sandbox without starting or waking it. Raises `not_found` if it does not exist."""
        return AsyncSandbox(self, load(SandboxInfo, await self._request("GET", f"/v1/sandboxes/{path_part(name)}")))

    def environment(self, name: str) -> AsyncEnvironment:
        """Return an object for the environment with this name. This makes no request, so the environment may
        not exist: call `create()` on it to create it.
        """
        return AsyncEnvironment(self, name)

    async def environments(self) -> list[EnvironmentInfo]:
        return load(list[EnvironmentInfo], (await self._request("GET", "/v1/environments"))["environments"])

    async def snapshots(self) -> list[Snapshot]:
        return load(list[Snapshot], (await self._request("GET", "/v1/snapshots"))["snapshots"])

    async def remove_snapshot(self, id: str) -> None:
        """Delete a snapshot. Sandboxes created from it are not affected."""
        await self._request("DELETE", f"/v1/snapshots/{path_part(id)}")

    async def whoami(self) -> Whoami:
        """Get the organization and the API key that this client uses."""
        return load(Whoami, await self._request("GET", "/v1/whoami"))

    async def usage(self) -> Usage:
        """Get how many sandboxes, units and snapshots the organization has, and its limits."""
        return load(Usage, await self._request("GET", "/v1/usage"))

    async def usage_days(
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
        params = present({"from": from_date, "to": to_date, "days": days, "tz": time_zone, "top": top})
        return load(UsageDays, await self._request("GET", "/v1/usage/days", params=params))

    async def billing(self) -> Billing:
        """Get the organization's prepaid balance, hourly cost, spend caps and unit limit."""
        return load(Billing, await self._request("GET", "/v1/billing"))

    async def set_billing(
        self,
        *,
        spend_cap_micros: int | Omit | None = OMIT,
        auto_top_up: dict[str, int] | Omit | None = OMIT,
    ) -> Billing:
        """Set the organization's monthly spend cap, auto top-up, or both. An argument you leave out stays the
        same, and None turns it off.

        Amounts are in micro-dollars: 1,000,000 is $1.
        `auto_top_up={"below_micros": 5_000_000, "amount_micros": 20_000_000}` pays $20 when the balance falls
        below $5.
        """
        body = given(spend_cap_micros=spend_cap_micros, auto_top_up=auto_top_up)
        return load(Billing, await self._request("PATCH", "/v1/billing", body))

    async def ledger(self, *, limit: int | None = None, before: int | None = None) -> Ledger:
        """List the organization's payments, credits and charges, newest first.

        Returns up to `limit` entries, 50 by default and at most 500. For the next page, pass the result's
        `next_before` as `before`.
        """
        params = present({"limit": limit, "before": before})
        return load(Ledger, await self._request("GET", "/v1/billing/ledger", params=params))

    async def metrics(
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
        return load(Metrics, await self._request("GET", "/v1/metrics", params=metrics_params(range, metrics, names)))

    async def keys(self) -> list[ApiKey]:
        """List the organization's API keys. The result has the first characters of each key in `prefix`,
        never the whole key.
        """
        return load(list[ApiKey], (await self._request("GET", "/v1/keys"))["keys"])

    async def create_key(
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
        if isinstance(expires_at, datetime):
            when = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
            expires_at = when.isoformat()
        body = present(
            {
                "name": name,
                "permissions": permissions,
                "sandboxes": sandboxes,
                "environments": environments,
                "expires_at": expires_at,
            }
        )
        return load(CreatedApiKey, await self._request("POST", "/v1/keys", body))

    async def revoke_key(self, id: str) -> None:
        """Revoke an API key. It stops working within a few seconds."""
        await self._request("DELETE", f"/v1/keys/{path_part(id)}")

    async def ssh_keys(self) -> list[SshKey]:
        return load(list[SshKey], (await self._request("GET", "/v1/ssh-keys"))["keys"])

    async def add_ssh_key(self, public_key: str, name: str | None = None) -> SshKey:
        """Add an SSH public key, which can then log in to every sandbox of the organization.

        `public_key` is the contents of a `.pub` file. Without a `name`, the key gets the comment at its end
        as its name.
        """
        body = {"public_key": public_key} if name is None else {"public_key": public_key, "name": name}
        return load(SshKey, await self._request("POST", "/v1/ssh-keys", body))

    async def remove_ssh_key(self, id: str) -> None:
        """Delete an SSH public key. You can no longer log in with it."""
        await self._request("DELETE", f"/v1/ssh-keys/{path_part(id)}")

    async def iterate(self, *, after: str | None = None, limit: int = 100) -> AsyncIterator[AsyncSandbox]:
        """Yield your sandboxes in name order, getting `limit` of them per request (at most 200).

        Pass a name as `after` to start with the sandbox that follows it.
        """
        while True:
            page = await self.api.list_sandboxes(query={"limit": limit, **({"after": after} if after else {})})
            for record in page["sandboxes"]:
                yield AsyncSandbox(self, load(SandboxInfo, record))
            cursor = page.get("next")
            if not cursor:
                return
            if after and cursor <= after:
                raise IslesError("invalid_response", "sandbox cursor did not advance")
            after = cursor

    async def list(self) -> builtins.list[AsyncSandbox]:
        """List every sandbox the API key can access, in name order."""
        return [sandbox async for sandbox in self.iterate()]
