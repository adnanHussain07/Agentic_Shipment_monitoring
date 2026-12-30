"""Lookups of one model reply run side by side. Anything that writes goes through the executor."""

import contextvars
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor


def run_parallel[T, R](work: Callable[[T], R], items: Sequence[T], limit: int) -> list[R]:
    """Results come back in the order of the items, whoever finishes first."""
    if len(items) < 2 or limit < 2:
        return [work(item) for item in items]
    with ThreadPoolExecutor(max_workers=min(limit, len(items))) as pool:
        # note: each needs its own copy of the context, or its span would lose the trace
        running = [pool.submit(contextvars.copy_context().run, work, item) for item in items]
        return [done.result() for done in running]


def without_repeats[T](items: Sequence[T], key: Callable[[T], str]) -> list[list[T]]:
    """Splits before a repeat, so the limit for a failing call sees the first failure."""
    groups: list[list[T]] = [[]]
    seen: set[str] = set()
    for item in items:
        if key(item) in seen:
            groups.append([])
            seen = set()
        seen.add(key(item))
        groups[-1].append(item)
    return groups
