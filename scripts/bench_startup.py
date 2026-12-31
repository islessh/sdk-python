"""Set ISLES_API_URL and ISLES_API_KEY for a disposable test account.

Run `uv run python scripts/bench_startup.py 10 1 50 250 2000` for ten size-1
sandboxes, one at a time. Optional gaps are in milliseconds. Like the JS SDK
benchmark, the first sample includes establishing the API connection.
"""

import argparse
import asyncio
import json
import os
from time import perf_counter
from typing import Literal, cast

from isles import AsyncIsles


def ms(end: float, start: float) -> float:
    return round((end - start) * 1000, 1)


async def benchmark(samples: int, size: Literal[1, 2, 4, 8], gaps: list[int]) -> None:
    async with AsyncIsles() as client:
        for sample in range(1, samples + 1):
            start = perf_counter()
            box = await client.sandbox(size=size)
            try:
                created = perf_counter()
                child = await box.spawn(["true"])
                started = perf_counter()
                status = await child.wait()
                done = perf_counter()
                if status.code or status.signal:
                    raise RuntimeError(f"First command failed with {status!r}")
                await box.run(["true"]).wait()
                second = perf_counter()
                paused = []
                last = second
                for gap in gaps:
                    await asyncio.sleep(gap / 1000)
                    before = perf_counter()
                    await box.run(["true"]).wait()
                    after = perf_counter()
                    paused.append({"gap_ms": gap, "idle_ms": ms(before, last), "exec_ms": ms(after, before)})
                    last = after
                result: dict[str, object] = {
                    "sample": sample,
                    "size": size,
                    "create_ms": ms(created, start),
                    "first_exec_ms": ms(done, created),
                    "create_to_started_ms": ms(started, start),
                    "create_to_exit_ms": ms(done, start),
                    "second_exec_ms": ms(second, done),
                }
                if paused:
                    result["paused"] = paused
                print(json.dumps(result), flush=True)
            finally:
                await box.delete()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("samples", type=int)
    parser.add_argument("size", type=int, nargs="?", default=2, choices=(1, 2, 4, 8))
    parser.add_argument("gap_ms", type=int, nargs="*")
    args = parser.parse_args()
    if args.samples < 1 or any(not 0 <= gap <= 2_147_483_647 for gap in args.gap_ms):
        parser.error("Use a positive sample count and idle gaps between 0 and 2147483647 ms")
    if not os.getenv("ISLES_API_URL") or not os.getenv("ISLES_API_KEY"):
        parser.error("Set ISLES_API_URL and ISLES_API_KEY for a test account")
    asyncio.run(benchmark(args.samples, cast(Literal[1, 2, 4, 8], args.size), args.gap_ms))
