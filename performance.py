"""Bounded, process-local timings. Store only a monotonic timestamp and milliseconds."""
import asyncio
from collections import defaultdict, deque
from functools import wraps
import math
import time

import aiohttp


class Performance:
    def __init__(self):
        self.windows = defaultdict(lambda: deque(maxlen=4096))

    def add(self, name, seconds):
        if math.isfinite(seconds) and seconds >= 0:
            self.windows[name].append((time.monotonic(), seconds * 1000))

    async def timed(self, name, awaitable):
        start = time.monotonic()
        try:
            return await awaitable
        finally:
            self.add(name, time.monotonic() - start)

    def snapshot(self):
        cutoff = time.monotonic() - 3600
        results = {}
        for name, samples in self.windows.items():
            while samples and samples[0][0] < cutoff:
                samples.popleft()
            if not samples:
                continue
            values = sorted(v for _, v in samples)
            n = len(values)
            results[name] = dict(n=n, last=round(samples[-1][1], 2), low=round(values[0], 2),
                                 avg=round(sum(values)/n, 2), high=round(values[-1], 2),
                                 p95=round(values[math.ceil(n*.95)-1], 2))
        return results

    async def watch_loop(self):
        while True:
            target = time.monotonic() + 1
            await asyncio.sleep(1)
            self.add('loop', max(0, time.monotonic() - target))

    def trace(self):
        trace = aiohttp.TraceConfig()

        async def start(session, ctx, params):
            if params.url.host in ('discord.com', 'discordapp.com') and params.url.path.startswith('/api/'):
                ctx.started = time.monotonic()

        async def end(session, ctx, params):
            if hasattr(ctx, 'started'):
                self.add('api', time.monotonic() - ctx.started)

        trace.on_request_start.append(start)
        trace.on_request_end.append(end)
        return trace


def timed_command(name):
    def decorate(fn):
        @wraps(fn)
        async def wrapped(self, *args, **kwargs):
            return await self.performance.timed(name, fn(self, *args, **kwargs))
        return wrapped
    return decorate


def timed_callback(client, name):
    """Measure the full interaction callback, including failed and denied commands."""
    def decorate(fn):
        @wraps(fn)
        async def wrapped(*args, **kwargs):
            return await client.performance.timed(name, fn(*args, **kwargs))
        return wrapped
    return decorate
