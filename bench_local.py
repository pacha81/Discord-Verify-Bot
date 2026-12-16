"""Synthetic encrypted database benchmark. Never touches real bot data."""
import asyncio
from pathlib import Path
import secrets
import statistics
import tempfile
import time
from storage import Requests


async def measure(store, query):
    async def once():
        start = time.perf_counter()
        row = await query(store.active, 1, 42)
        assert row['user_id'] == 42
        return (time.perf_counter() - start) * 1000

    lag = []
    async def watch():
        while True:
            start = time.perf_counter()
            await asyncio.sleep(.005)
            lag.append(max(0, (time.perf_counter()-start)*1000-5))

    task = asyncio.create_task(watch())
    for parallel in (1, 8):
        samples = []
        for _ in range(400 // parallel):
            samples.extend(await asyncio.gather(*(once() for _ in range(parallel))))
        print('read',parallel,'p50/p95 ms',round(statistics.median(samples),3),round(sorted(samples)[379],3))
    task.cancel()
    await asyncio.gather(task,return_exceptions=True)
    print('loop lag p95 ms',round(sorted(lag)[int(.95*len(lag))],3) if lag else '-')


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        store = Requests(Path(tmp)/'benchmark.sqlite3', secrets.token_bytes(32))
        with store.instance():
            with store.open() as db:
                db.executemany("INSERT INTO requests(guild_id,user_id,status) VALUES (1,?,'approved')", ((n,) for n in range(50000)))
            store.start(1,42)
            print('baseline')
            await measure(store,asyncio.to_thread)
            print('reused connection')
            await measure(store,store.run)


if __name__ == '__main__':
    asyncio.run(main())
