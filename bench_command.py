"""Synthetic /verify test, two independent 80 ms awaits and no Discord traffic."""
import asyncio
from pathlib import Path
import statistics
from tempfile import TemporaryDirectory
import time
from unittest.mock import AsyncMock, Mock

from bot import Settings, VerifyBot
from storage import Requests


async def main():
    with TemporaryDirectory() as folder:
        store = Requests(Path(folder) / 'local.db', b'x'*32)
        with store.instance():
            client = VerifyBot(Settings(1,2,3,4,5,6,None,None), store)
            client.started = True
            interaction = Mock(response=AsyncMock(), followup=AsyncMock())
            member = Mock(id=11,send=AsyncMock())
            member.get_role.side_effect=lambda key:key if key==2 else None

            async def defer(**kwargs):
                await asyncio.sleep(.08)

            async def get_member(*args):
                await asyncio.sleep(.08)
                return member

            interaction.response.defer = defer
            client.member = get_member
            times = []
            for _ in range(12):
                interaction.user.id = 100 + len(times)
                start = time.monotonic()
                await client.verify(interaction)
                times.append((time.monotonic()-start)*1000)
            assert member.send.await_count == 12
            print('verify synthetic median ms',round(statistics.median(times),2))
            await client.close()


if __name__ == '__main__':
    asyncio.run(main())
