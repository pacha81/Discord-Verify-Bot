import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, AsyncMock, patch

import discord
import discord_catalog as catalog
from server_runtime import ServerRuntime


class CatalogTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.guild = Mock(id=1, unavailable=False)
        self.guild.name = 'private-server'
        self.guild.me.top_role = 10
        self.guild.me.guild_permissions.manage_roles = True
        self.guild.get_role.side_effect = lambda i: self.roles.get(i)
        class Role(int):
            managed = False
            permissions = discord.Permissions.none()
            def is_default(self):
                return False
        self.roles = {i:Role(i) for i in (2,3,4)}
        self.guild.roles=[]
        self.guild.voice_channels=[]
        self.guild.text_channels=[]
        self.guild.get_channel.return_value=Mock(spec=discord.VoiceChannel)
        self.worker=Mock(review_channel=AsyncMock(return_value=Mock()))
        self.values=dict(zip(catalog.ROUTING,['2','3','4','5','6','','','self_join']))

    async def test_valid_and_foreign_role(self):
        await catalog.validate(self.worker,self.guild,self.values)
        self.assertEqual(self.worker.review_channel.await_args.args[1].review,5)
        for role in ('4','1','99'):
            with self.assertRaises(ValueError):
                await catalog.validate(self.worker,self.guild,dict(self.values,VERIFIED_ROLE_ID=role))
        self.guild.me.top_role=3
        with self.assertRaises(ValueError):
            await catalog.validate(self.worker,self.guild,self.values)

    async def test_wrong_channel(self):
        self.guild.get_channel.return_value=Mock(spec=discord.TextChannel)
        with self.assertRaises(ValueError):
            await catalog.validate(self.worker,self.guild,self.values)

    async def test_privacy(self):
        self.guild.me.roles=[]
        channel=Mock(type=discord.ChannelType.text)
        channel.overwrites_for.return_value.view_channel=True
        self.guild.fetch_channel=AsyncMock(return_value=channel)
        with self.assertRaisesRegex(ValueError,'everyone'):
            await ServerRuntime.review_channel(self.worker,self.guild,Mock(review=5,moderator=4))

    async def test_encrypted_round_trip(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        key=b'X'*32
        self.enterContext(patch('vault.master',return_value=key))
        client=Mock(servers={1:self.worker},store=Mock(key=key))
        client.get_guild.return_value=self.guild
        for server in ('1','11'):
            future=asyncio.create_task(asyncio.to_thread(catalog.request,root,server))
            for _ in range(100):
                if (root/'data/catalog.request').exists():
                    break
                await asyncio.sleep(.01)
            await catalog.serve(client,root/'data')
            if server=='1':
                self.assertEqual((await future)['server'],'private-server')
            else:
                with self.assertRaises(ValueError):
                    await future
            self.assertFalse(list((root/'data').glob('catalog.*')))
