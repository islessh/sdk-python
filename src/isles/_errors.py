from __future__ import annotations

from dataclasses import dataclass


class IslesError(Exception):
    """An error from the API, a node or the SDK. `code` is stable, and the message is for people."""

    code: str
    """A stable error code, such as `not_found`."""
    status: int
    """The HTTP status, or 0 if no response arrived."""

    def __init__(
        self,
        code: str,
        message: str,
        status: int = 0,
        *,
        request_id: str | None = None,
        retry_after: int | None = None,
        units_limit: int | None = None,
    ) -> None:
        self.request_id = request_id
        self.retry_after = retry_after
        self.units_limit = units_limit
        super().__init__(message)
        self.code = code
        self.status = status

    @property
    def message(self) -> str:
        return str(self.args[0]) if self.args else ""


@dataclass(frozen=True, slots=True)
class CommandResult:
    """The result of a finished command."""

    code: int
    """The exit status, or -1 if a signal killed the process."""
    signal: int
    """The signal that killed the process, or 0."""
    stdout: str
    stderr: str
    ok: bool
    """True if the command exited with 0, did not time out and was not cancelled."""


class ExecError(IslesError):
    """A command exited with a non-zero status, was killed by a signal, timed out or was cancelled.

    Its `code` is `command_failed`. `exit_code`, `signal`, `stdout` and `stderr` come from the command.
    """

    command: str
    """The command that ran: the script, or the arguments joined by spaces."""
    result: CommandResult
    timed_out: bool

    def __init__(self, command: str, result: CommandResult, reason: str | None = None, timed_out: bool = False) -> None:
        how = reason or (f"was killed by signal {result.signal}" if result.signal else f"exited with {result.code}")
        stderr = result.stderr.strip()
        super().__init__("command_failed", f"{command} {how}" + (f": {stderr[-2000:]}" if stderr else ""))
        self.command = command
        self.result = result
        self.timed_out = timed_out

    @property
    def exit_code(self) -> int:
        return self.result.code

    @property
    def signal(self) -> int:
        return self.result.signal

    @property
    def stdout(self) -> str:
        return self.result.stdout

    @property
    def stderr(self) -> str:
        return self.result.stderr
