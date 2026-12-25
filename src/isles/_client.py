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
from ._sandbox import AsyncSandbox, egress_body, metrics_params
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
    """The isles API, with async methods.

    The API key defaults to `ISLES_API_KEY` and the API URL to `ISLES_API_URL`, which must be an
    https URL unless it is on this computer. Pass `http_client` to use your own `httpx.AsyncClient`,
    for proxies or custom timeouts.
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
        """The variables and secrets of the default environment, for sandboxes created without naming one."""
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
        """Close the HTTP connections. Sandboxes and their processes are not affected."""
        if self._client is not None and self._own_client:
            await self._client.aclose()
            self._client = None

    def reset(self) -> None:
        """Drop the HTTP connections without closing them, in a child process after a fork."""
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
        """Return the running sandbox with this name, creating it if it does not exist.

        Repeated calls with the same name return the same sandbox, and the options apply only when it is
        created. Without a name, create a sandbox with a generated name. `size` is in units of 2 vCPUs and
        4 GiB. The default is 1, and 2 is recommended for coding agents. `idle_timeout` is the seconds of
        inactivity before it sleeps. `environment` is the one whose variables, secrets and connections it
        gets, instead of the default environment.
        """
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
        """Return an existing sandbox. Raises `not_found` if it does not exist."""
        return AsyncSandbox(self, load(SandboxInfo, await self._request("GET", f"/v1/sandboxes/{path_part(name)}")))

    def environment(self, name: str) -> AsyncEnvironment:
        """Return the environment with this name. This makes no request: `create()` creates it."""
        return AsyncEnvironment(self, name)

    async def environments(self) -> list[EnvironmentInfo]:
        return load(list[EnvironmentInfo], (await self._request("GET", "/v1/environments"))["environments"])

    async def snapshots(self) -> list[Snapshot]:
        return load(list[Snapshot], (await self._request("GET", "/v1/snapshots"))["snapshots"])

    async def remove_snapshot(self, id: str) -> None:
        """Remove a snapshot. Sandboxes created from it are not affected."""
        await self._request("DELETE", f"/v1/snapshots/{path_part(id)}")

    async def whoami(self) -> Whoami:
        """Return the organization and the API key in use."""
        return load(Whoami, await self._request("GET", "/v1/whoami"))

    async def usage(self) -> Usage:
        """Return the organization's sandbox and snapshot counts and their limits."""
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
        """Return the organization's usage for each day of a range, both ends included.

        Dates are `YYYY-MM-DD`. Without `from_date`, the range is `days` days (default 30) ending at
        `to_date` (default today). `time_zone` is an IANA name that sets day boundaries, UTC by default.
        `top` is the number of most-used sandboxes listed separately in each day (default 10).
        """
        params = present({"from": from_date, "to": to_date, "days": days, "tz": time_zone, "top": top})
        return load(UsageDays, await self._request("GET", "/v1/usage/days", params=params))

    async def billing(self) -> Billing:
        """Return the organization's balance, burn rate, spend caps and limits."""
        return load(Billing, await self._request("GET", "/v1/billing"))

    async def set_billing(
        self,
        *,
        spend_cap_micros: int | Omit | None = OMIT,
        auto_top_up: dict[str, int] | Omit | None = OMIT,
    ) -> Billing:
        """Set the monthly spend cap, auto top-up (`below_micros`, `amount_micros`), or both. None turns one off."""
        body = given(spend_cap_micros=spend_cap_micros, auto_top_up=auto_top_up)
        return load(Billing, await self._request("PATCH", "/v1/billing", body))

    async def ledger(self, *, limit: int | None = None, before: int | None = None) -> Ledger:
        """Return payments, credits and charges, newest first. Pass `next_before` as `before` for the next page."""
        params = present({"limit": limit, "before": before})
        return load(Ledger, await self._request("GET", "/v1/billing/ledger", params=params))

    async def metrics(
        self,
        *,
        range: MetricsRange | None = None,
        metrics: list[MetricKind] | None = None,
        names: list[str] | None = None,
    ) -> Metrics:
        """Return the resource use of every sandbox, or of those in `names`, keyed by name. At most 200 sandboxes."""
        return load(Metrics, await self._request("GET", "/v1/metrics", params=metrics_params(range, metrics, names)))

    async def keys(self) -> list[ApiKey]:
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
        """Create an API key. Its `key` field holds the key itself, which the API never shows again.

        `sandboxes` and `environments` limit the key to those names. A key cannot grant more than it has.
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
        """Add a public key (a `.pub` file's contents) that can log in to every sandbox of the organization."""
        body = {"public_key": public_key} if name is None else {"public_key": public_key, "name": name}
        return load(SshKey, await self._request("POST", "/v1/ssh-keys", body))

    async def remove_ssh_key(self, id: str) -> None:
        """Remove an SSH key. It stops working immediately."""
        await self._request("DELETE", f"/v1/ssh-keys/{path_part(id)}")

    async def iterate(self, *, after: str | None = None, limit: int = 100) -> AsyncIterator[AsyncSandbox]:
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
        """List all accessible sandboxes in name order."""
        return [sandbox async for sandbox in self.iterate()]
