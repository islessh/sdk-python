"""The shapes of API responses, and of the dictionaries some methods take."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, TypeAlias, TypedDict

from .control import Health as Health
from .control import Operation as Operation
from .control import State

SandboxState: TypeAlias = State

Permission = Literal[
    "sandboxes:read",
    "sandboxes:use",
    "sandboxes:manage",
    "snapshots:read",
    "snapshots:manage",
    "environments:read",
    "environments:use",
    "environments:manage",
    "connections:read",
    "connections:use",
    "connections:manage",
    "keys:read",
    "keys:manage",
    "usage:read",
    "audit:read",
    "members:read",
    "members:manage",
    "billing:read",
    "billing:manage",
]

MetricsRange = Literal["1h", "24h", "7d", "30d"]
MetricKind = Literal["cpu", "memory", "net", "disk", "connections"]
EnvKind = Literal["secret", "variable"]


@dataclass(slots=True)
class Egress:
    """The outbound connections a sandbox can make: `open`, `deny`, or `allow` only the listed CIDRs and domains."""

    mode: Literal["open", "deny", "allow"]
    cidrs: list[str] | None = None
    domains: list[str] | None = None


class _EgressMode(TypedDict):
    mode: Literal["open", "deny", "allow"]


class EgressParam(_EgressMode, total=False):
    cidrs: list[str]
    domains: list[str]


@dataclass(slots=True)
class HttpsPort:
    """A port served over HTTPS at `url`, with no token."""

    port: int
    kind: Literal["https"]
    url: str


@dataclass(slots=True)
class RawPort:
    """A port reachable over TCP and UDP at `address`, which is `host:public_port`."""

    port: int
    kind: Literal["raw"]
    address: str
    public_port: int


Port: TypeAlias = HttpsPort | RawPort


@dataclass(slots=True)
class Ssh:
    """`ssh -p <port> <user>@<host>`, with a key added through `add_ssh_key`."""

    host: str
    port: int
    user: str
    host_keys: list[str]


@dataclass(slots=True)
class NodeAccess:
    """The sandbox's address on its node, and a token for it that expires at `expires_at` (Unix seconds)."""

    url: str
    token: str = field(repr=False)
    expires_at: int


@dataclass(slots=True)
class AbuseHold:
    id: str
    reason: str
    review_required: bool


@dataclass(slots=True)
class SandboxInfo:
    """A sandbox as the API returns it. HTTPS ports are at `<name>--<port>.<domain>`."""

    name: str
    id: str
    revision: int
    state: SandboxState
    health: Health
    operation: Operation | None
    operation_id: str | None
    inactive_since: str | None
    host: str
    url_token: str | None = field(repr=False)
    ports: list[Port]
    ssh: Ssh
    egress: Egress
    idle_timeout: int
    size: int
    vcpus: int
    memory_mib: int
    created_at: str
    environment: str
    spend_cap_micros: int | None
    stopped_for: str | None
    environment_outdated: bool = False
    """True if the sandbox's environment or `default` changed since the sandbox last started."""
    node: NodeAccess | None = None
    """Absent if the API key lacks `sandboxes:use`."""
    desktop_url: str | None = None
    archived: bool = False
    """True when the sandbox must be fetched from archive storage."""
    delete_at: str | None = None
    """Earliest scheduled deletion under the inactive retention policy."""
    abuse_hold: AbuseHold | None = None
    """Present while networking is paused."""


@dataclass(slots=True)
class Snapshot:
    id: str
    source: str
    created_at: str
    stored: bool
    """True once the snapshot is in storage. Any node can then use it."""
    stored_bytes: int | None
    billed_bytes: int | None
    size: int


@dataclass(slots=True)
class SandboxUsage:
    count: int
    units: int
    limit: int | None = None
    """The limits are None if the API key is limited to some sandboxes or environments."""
    units_limit: int | None = None


@dataclass(slots=True)
class SnapshotUsage:
    count: int
    stored_bytes: int
    limit: int | None = None
    stored_bytes_limit: int | None = None


@dataclass(slots=True)
class Usage:
    """The organization's sandbox and snapshot counts and their limits."""

    sandboxes: SandboxUsage | None = None
    snapshots: SnapshotUsage | None = None


@dataclass(slots=True)
class Prices:
    """Prices in US dollars. A `_micros` field holds micro-dollars, and the same field without it holds dollars."""

    currency: str
    unit_hour_micros: int
    unit_hour: str
    snapshot_gib_month_micros: int
    snapshot_gib_month: str
    snapshot_free_bytes: int
    snapshot_month_seconds: int


@dataclass(slots=True)
class UsageDay:
    date: str
    start: str
    unit_seconds: int
    cost_micros: int
    compute_cost_micros: int
    snapshot_cost_micros: int
    sandboxes: dict[str, int]
    other_unit_seconds: int
    snapshot_bytes: int
    snapshot_byte_seconds: int


@dataclass(slots=True)
class UsageDaySandbox:
    id: str
    name: str
    size: int
    removed: bool
    seconds: int
    unit_seconds: int
    cost_micros: int


@dataclass(slots=True)
class ComputeTotal:
    seconds: int
    unit_seconds: int
    cost_micros: int
    cost: str


@dataclass(slots=True)
class SnapshotTotal:
    byte_seconds: int
    bytes: int
    cost_micros: int
    cost: str


@dataclass(slots=True)
class UsageDays:
    """The organization's usage for each day of a range, in unit-seconds and micro-dollars."""

    from_: str = field(metadata={"json": "from"})
    to: str
    time_zone: str
    estimate: bool
    days: list[UsageDay]
    sandboxes: list[UsageDaySandbox]
    compute: ComputeTotal
    snapshots: SnapshotTotal
    cost_micros: int
    cost: str
    prices: Prices


@dataclass(slots=True)
class BillingTier:
    name: str
    min_paid_micros: int
    min_days: int
    max_units: int


@dataclass(slots=True)
class Billing:
    """The organization's prepaid balance, burn rate, spend caps and limits."""

    currency: str
    balance_micros: int
    balance: str
    paid_in_micros: int
    first_paid_at: str | None
    card_on_file: bool
    tier: dict[str, Any] | None
    limits: dict[str, Any]
    burn: dict[str, Any]
    runs_out_at: str | None
    spend: dict[str, Any]
    auto_top_up: dict[str, Any]
    depleted_at: str | None
    recovered_at: str | None
    stop_at: str | None
    stopped_at: str | None
    delete_at: str | None
    deleted_at: str | None
    metered_to: str
    prices: Prices
    tiers: list[BillingTier]


@dataclass(slots=True)
class LedgerEntry:
    id: int
    at: str
    kind: Literal["top_up", "credit", "usage", "refund", "adjustment"]
    amount_micros: int
    amount: str
    detail: dict[str, Any]


@dataclass(slots=True)
class Ledger:
    entries: list[LedgerEntry]
    next_before: int | None
    """Pass it as `before` for the next page. None on the last page."""


@dataclass(slots=True)
class ConnectionUse:
    """One sandbox's traffic through one connection, with a value for each step of the window."""

    id: str
    name: str
    requests: list[int]
    refused: list[int]
    bytes_sent: list[int]
    bytes_received: list[int]


@dataclass(slots=True)
class MetricSeries:
    """A sandbox's resource use, one value per point of the window, None where it was not running."""

    available: bool
    cpu_percent: list[float | None] | None = None
    memory_used_mib: list[float | None] | None = None
    net_in_bytes_per_sec: list[float | None] | None = None
    net_out_bytes_per_sec: list[float | None] | None = None
    disk_read_bytes_per_sec: list[float | None] | None = None
    disk_write_bytes_per_sec: list[float | None] | None = None
    connections: list[ConnectionUse] | None = None


@dataclass(slots=True)
class SandboxMetrics(MetricSeries):
    """One sandbox's metrics: a point every `step` seconds from `start` (Unix seconds)."""

    name: str = ""
    range: MetricsRange = "1h"
    step: int = 0
    start: int = 0
    end: int = 0


@dataclass(slots=True)
class Metrics:
    """Many sandboxes' metrics, keyed by name: a point every `step` seconds from `start` (Unix seconds)."""

    range: MetricsRange
    step: int
    start: int
    end: int
    sandboxes: dict[str, MetricSeries]


@dataclass(slots=True)
class SshKey:
    id: str
    name: str
    public_key: str
    created_at: str


@dataclass(slots=True)
class ApiKey:
    id: str
    name: str
    prefix: str
    created_at: str
    last_used_at: str | None
    permissions: list[Permission]
    sandboxes: list[str] | None
    """The only sandboxes the key can access. None means any."""
    environments: list[str] | None
    """The only environments the key can access. None means any."""
    expires_at: str | None


@dataclass(slots=True)
class CreatedApiKey(ApiKey):
    key: str = field(default="", repr=False)
    """The key itself. The API never shows it again."""


@dataclass(slots=True)
class Whoami:
    org: str
    org_name: str
    key: ApiKey | None = None


@dataclass(slots=True)
class EnvEntry:
    name: str
    kind: EnvKind
    value: str | None
    """None for a secret. The API never returns a secret's value."""
    created_at: str
    updated_at: str


class _EnvName(TypedDict):
    name: str
    kind: EnvKind


class EnvInput(_EnvName, total=False):
    """A variable or secret to set. A secret without `value` keeps its current value."""

    value: str


@dataclass(slots=True)
class EnvironmentInfo:
    name: str
    description: str
    version: int
    """The latest version. Each change to the entries adds one."""
    entries: int
    sandboxes: int
    created_at: str | None
    updated_at: str | None


@dataclass(slots=True)
class EnvChange:
    name: str
    kind: EnvKind
    change: Literal["added", "changed", "removed"]


@dataclass(slots=True)
class EnvironmentVersion:
    version: int
    created_at: str
    created_by: str | None
    changes: list[EnvChange]


@dataclass(slots=True)
class EnvName:
    name: str
    kind: EnvKind


@dataclass(slots=True)
class EnvironmentDiff:
    from_: int = field(metadata={"json": "from"})
    to: int
    added: list[EnvName]
    changed: list[EnvName]
    """Entries present at both versions whose value or kind changed."""
    removed: list[EnvName]


@dataclass(slots=True)
class GitHubInstallation:
    admin: bool
    installation_id: int
    account: str
    repositories: list[str]
    permissions: dict[str, str]


@dataclass(slots=True)
class Connection:
    """A credential that sandboxes use without access to the secret."""

    id: str
    name: str
    preset: str
    hosts: list[str]
    url: str
    header: str
    format: str
    variables: dict[str, str]
    blocked: bool
    status: Literal["ok", "blocked", "needs_sign_in"]
    sign_in: str | None
    needs_sign_in: bool
    expires_at: str | None
    agents: list[str]
    environments: list[str]
    github: GitHubInstallation | None
    mcp: str | None
    created_at: str
    updated_at: str
    mcp_agents: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ConnectionPreset:
    name: str
    sign_in: str | None
    hosts: list[str]
    header: str
    format: str
    variables: dict[str, str]


@dataclass(slots=True)
class SignInKind:
    name: str
    title: str
    preset: str
    hosts: list[str]
    flow: Literal["device", "token"]
    url: str | None = None
    command: str | None = None


@dataclass(slots=True)
class SignIn:
    """A sign-in in progress. For `device`, the person enters `code` at `url`. For `token`, they run `command`."""

    id: str
    provider: str
    connection: str
    status: Literal["pending"]
    expires_at: str
    flow: Literal["device", "token"] | None = None
    url: str | None = None
    code: str | None = None
    interval: int | None = None
    command: str | None = None


@dataclass(slots=True)
class GitHubInstall:
    url: str
    state: str
    expires_at: str


@dataclass(slots=True)
class Repository:
    name: str
    private: bool
    access: str


@dataclass(slots=True)
class AgentConnectionKind:
    preset: str
    sign_in: str | None
    default_model: str | None
    variables: list[str]
    files: list[str]
    connections: list[str]


@dataclass(slots=True)
class Agent:
    name: str
    title: str
    command: str
    sign_in_command: str | None
    connection: str | None
    model: str | None
    ready: bool
    """True if the agent works in a sandbox started now."""
    accepts: list[AgentConnectionKind]


@dataclass(slots=True)
class AgentModels:
    agent: str
    connection: str
    models: list[str]
    listed: bool


@dataclass(slots=True)
class Exit:
    """How a process ended. `code` is its exit code, or -1 if a signal killed it. `signal` is the number of
    that signal, or 0.
    """

    code: int
    signal: int


class _Move(TypedDict):
    type: Literal["move"]
    x: int
    y: int


class _ClickAt(TypedDict):
    type: Literal["click"]
    x: int
    y: int


class _Click(_ClickAt, total=False):
    button: Literal["left", "middle", "right"]
    count: int


class _Press(TypedDict):
    type: Literal["down", "up"]


class _Button(_Press, total=False):
    button: Literal["left", "middle", "right"]


class _ScrollType(TypedDict):
    type: Literal["scroll"]


class _Scroll(_ScrollType, total=False):
    dx: int
    dy: int


class _Text(TypedDict):
    type: Literal["text", "clipboard"]
    text: str


class _Key(TypedDict):
    type: Literal["key"]
    key: str


DesktopAction: TypeAlias = _Move | _Click | _Button | _Scroll | _Text | _Key
"""One desktop action. Positions are in pixels from the top left. Scrolling down and right is positive."""
