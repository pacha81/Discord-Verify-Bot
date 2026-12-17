"""Offline load on disposable SQLCipher data. No Discord traffic."""
import asyncio
from datetime import datetime, timezone
from pathlib import Path
import secrets
import statistics
from tempfile import TemporaryDirectory
import time
from unittest.mock import AsyncMock, Mock

import psutil
from bot import Settings, VerifyBot
from storage import Requests


async def run(db):
    client = VerifyBot(Settings(1, 2, 3, 4, 5, 6, None, None), db)
    channel = Mock(id=5, send=AsyncMock())
    member = Mock()
    client.dm = AsyncMock()

    async def fetch_channel(*args):
        await asyncio.sleep(.08)
        return channel

    async def fetch_member(*args):
        await asyncio.sleep(.08)
        return member

    client.review_channel = fetch_channel
    client.member = fetch_member
    audio = Mock(size=10, read=AsyncMock(return_value=b'example'))
    samples = []
    for n in range(8):
        row = db.start(1, n)
        msg = Mock(id=n+1, author=Mock(id=n), attachments=[audio], created_at=datetime.now(timezone.utc))
        channel.send.return_value = Mock(id=n+11)
        start = time.perf_counter()
        await client.upload_recording(msg, Mock(filesize_limit=100), row)
        samples.append((time.perf_counter()-start)*1000)
        assert db.active(1, n)['status'] == 'pending'
    print('upload synthetic median ms', round(statistics.median(samples), 2))

    process = psutil.Process()
    for total in (100, 500, 1000):
        queue = iter(range(total))
        async def worker():
            for user in queue:
                row = await db.run(db.start, 2, user)
                assert await db.run(db.change, row['id'], 'awaiting', 'pending')
                assert await db.run(db.change, row['id'], 'pending', 'approved')
        process.cpu_percent()
        start = time.perf_counter()
        await asyncio.gather(*(worker() for _ in range(16)))
        print(total, 'requests, seconds', round(time.perf_counter()-start, 3),
              'CPU %', process.cpu_percent(), 'RSS MiB', round(process.memory_info().rss/2**20, 2))
        assert not db.interrupted(2, 'awaiting') and not db.interrupted(2, 'pending')


if __name__ == '__main__':
    with TemporaryDirectory() as folder:
        store = Requests(Path(folder)/'load.db', secrets.token_bytes(32))
        with store.instance():
            asyncio.run(run(store))
