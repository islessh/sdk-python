"""Runs the async implementation for the sync client, on an event loop in a background thread."""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import weakref
from collections.abc import AsyncIterator, Awaitable, Coroutine, Generator
from typing import Any, Protocol, TypeVar, cast

T = TypeVar("T")


class Resettable(Protocol):
    def reset(self) -> None: ...


class Portal:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._tracked: weakref.WeakSet[Resettable] = weakref.WeakSet()
        self._parent_loop: asyncio.AbstractEventLoop | None = None

    def track(self, thing: Resettable) -> None:
        """Reset this in a child process after a fork: its connections belong to the parent."""
        self._tracked.add(thing)

    def _after_fork(self) -> None:
        # The loop's thread does not exist in the child. The loop stays referenced so that nothing
        # finalizes it: it shares its selector with the parent's.
        self._parent_loop = self._loop
        self._lock = threading.Lock()
        self._loop = None
        self._thread = None
        for thing in self._tracked:
            thing.reset()

    def loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is None:
                loop = asyncio.new_event_loop()
                thread = threading.Thread(target=loop.run_forever, name="isles", daemon=True)
                thread.start()
                self._loop, self._thread = loop, thread
            return self._loop

    def call(self, work: Coroutine[Any, Any, T]) -> T:
        if sys.is_finalizing():
            # The loop's thread no longer runs, so the call would never return.
            work.close()
            raise RuntimeError("the sync isles client cannot be called while Python is shutting down")
        loop = self.loop()
        if threading.current_thread() is self._thread:
            work.close()
            raise RuntimeError(
                "the sync isles client cannot be called from its own thread, such as from an output listener: "
                "use AsyncIsles there"
            )
        future = asyncio.run_coroutine_threadsafe(work, loop)
        try:
            return future.result()
        except BaseException:
            # On KeyboardInterrupt the work is still running: cancel it, which stops a command.
            future.cancel()
            raise

    def submit(self, work: Coroutine[Any, Any, Any]) -> None:
        """Run work without waiting for it."""
        asyncio.run_coroutine_threadsafe(work, self.loop())

    def iterate(self, source: AsyncIterator[T]) -> Generator[T, None, None]:
        async def following() -> tuple[bool, T | None]:
            try:
                return True, await source.__anext__()
            except StopAsyncIteration:
                return False, None

        try:
            while True:
                more, item = self.call(following())
                if not more:
                    return
                yield cast(T, item)
        finally:
            close = getattr(source, "aclose", None)
            if close is None or sys.is_finalizing():
                pass
            elif threading.current_thread() is self._thread:
                # The garbage collector ended the generator on the loop's own thread, which cannot wait for itself.
                self.submit(_await(close()))
            else:
                self.call(_await(close()))


async def _await(work: Awaitable[T]) -> T:
    return await work


portal = Portal()

if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=portal._after_fork)
