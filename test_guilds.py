import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import discord

import admin_tools
import bot
import guilds
from storage import Requests


class ServerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(admin_tools, 'ROOT', self.root))
        (self.root / '.env').write_text('GUILD_ID=1\nMAIN_VOICE_CHANNEL_ID=6\n')
        self.db = Requests(self.root / 'data/verify.sqlite3')
        self.enterContext(self.db.instance())
        self.path = self.root / 'data/servers.json'
        self.profile = dict(zip(guilds.FIELDS[:6], map(str, range(11, 17))))
        self.path.write_text(json.dumps([self.profile]))
        self.client = bot.VerifyBot(bot.Settings(1, 2, 3, 4, 5, 6, None, None),
                                    self.db, guilds.extras(1, self.root))
        self.other = self.client.servers[11]

    def test_commands_and_buttons(self):
        for server in self.client.servers.values():
            commands = self.client.tree.get_commands(guild=server.configured_guild)
            self.assertEqual(len(commands), 11)
            self.assertIs(self.client.route(Mock(guild_id=server.cfg.guild)), server)
        self.assertIsNot(self.client.verifying, self.other.verifying)
        self.assertIs(self.client.shared_uploads, self.other.shared_uploads)

    async def test_routing(self):
        self.client.dm = AsyncMock()
        self.client.handle_dm = AsyncMock()
        self.other.handle_dm = AsyncMock()
        for guild in (1, 11):
            row = self.db.start(guild, 7)
            self.assertTrue(self.db.bind_prompt(row['id'], guild, 7, guild + 100))
        msg = Mock(channel=Mock(spec=discord.DMChannel), author=Mock(id=7, bot=False))
        for ref in (None, 222):
            msg.reference = Mock(message_id=ref)
            await self.client.on_message(msg)
        msg.reference.message_id = 111
        msg.author.id = 8
        await self.client.on_message(msg)
        msg.author.id = 7
        await self.client.on_message(msg)
        self.other.handle_dm.assert_awaited_once_with(msg, row['id'])
        self.client.handle_dm.assert_not_awaited()
        self.assertTrue(self.db.change(row['id'], 'awaiting', 'pending'))
        self.assertTrue(self.db.change(row['id'], 'pending', 'awaiting'))
        self.assertIsNone(self.db.prompt_target(7, 111))

    def test_separate_settings_and_history(self):
        self.assertEqual(admin_tools.servers(), ['1', '11'])
        values = admin_tools.settings('11')
        values['MAIN_VOICE_CHANNEL_ID'] = '19'
        admin_tools.save(values, '11')
        self.assertEqual(admin_tools.settings('11'), values)
        self.assertEqual(admin_tools.settings()['MAIN_VOICE_CHANNEL_ID'], '6')
        with self.assertRaises(ValueError):
            admin_tools.save(values, '22')
        key = self.db.start(11, 7)['id']
        self.db.change(key, 'awaiting', 'rejected', moderator_id=14)
        with patch('admin_tools.vault.master', return_value=None):
            self.assertEqual(admin_tools.decisions(), [])
            self.assertEqual(admin_tools.decisions('11')[0]['id'], key)

    def test_invalid_profiles(self):
        for row in (dict(self.profile, GUILD_ID='01'), dict(self.profile, DISCORD_TOKEN=''),
                    dict(self.profile, UPLOAD_LIMIT='invalid')):
            self.path.write_text(json.dumps([row]))
            with self.assertRaises(ValueError):
                guilds.extras(1, self.root)
