from __future__ import annotations

from dataclasses import dataclass


class IslesError(Exception):
    """An error from the API, a sandbox or the SDK. Check `code` in your program, because the wording of the
    message can change.

    `code` is a fixed string, such as `not_found`: see [Errors](https://docs.isles.sh/errors). `status` is the
    HTTP status, or 0 if there was no response. `retry_after` is how many seconds to wait before you retry, or
    None. `request_id` identifies the request if you contact support, or is None.
    """

    code: str
    """A fixed error code, such as `not_found`."""
    status: int
    """The HTTP status, or 0 if there was no response."""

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
    """The result of a finished command.

    `code` is its exit code, or -1 if a signal killed it. `signal` is the number of that signal, or 0. `ok` is
    True if the exit code is 0 and the command did not reach its time limit.
    """

    code: int
    """The exit code, or -1 if a signal killed the command."""
    signal: int
    """The number of the signal that killed the command, or 0."""
    stdout: str
    stderr: str
    ok: bool
    """True if the command exited with 0 and did not reach its time limit."""


class ExecError(IslesError):
    """Raised when a command exits with a code other than 0, is killed by a signal or reaches its time limit.

    The error's `code` is always `command_failed`. For the command's own exit code, use `exit_code`. `result`
    is the full `CommandResult`, and `timed_out` is True if the command reached its time limit.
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
