import unittest
from unittest.mock import AsyncMock, Mock

import discord
from bot import Settings, VerifyBot


class CommandAccessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        other = dict(GUILD_ID='11', REQUIRED_ROLE_ID='12', VERIFIED_ROLE_ID='13',
                     MODERATOR_ROLE_ID='14', MODERATION_CHANNEL_ID='15', MAIN_VOICE_CHANNEL_ID='16')
        self.bot = VerifyBot(Settings(1,2,3,4,5,6,None,None), Mock(), {'11':other})
        self.public = {'appeal','cancel','help','status','verify'}

    def test_discord_payload(self):
        self.assertFalse(self.bot.tree.get_commands())
        for worker in self.bot.servers.values():
            entries = self.bot.tree.get_commands(guild=worker.configured_guild)
            payload = {cmd.name:cmd.to_dict(self.bot.tree)['default_member_permissions'] for cmd in entries}
            self.assertEqual({k for k,v in payload.items() if v is None}, self.public)
            self.assertEqual(sum(v==0 for v in payload.values()),10)

    async def test_role_check_for_all_commands(self):
        for worker in self.bot.servers.values():
            for cmd in self.bot.tree.get_commands(guild=worker.configured_guild):
                with self.subTest(server=worker.cfg.guild,command=cmd.name):
                    for role in (None,worker.cfg.required,worker.cfg.verified,4,14):
                        user=Mock(spec=discord.Member)
                        user.get_role.side_effect=lambda key: key if key==role else None
                        it=Mock(guild_id=worker.cfg.guild,user=user)
                        it.permissions.administrator=True
                        allowed=cmd.name in self.public or role==worker.cfg.moderator
                        self.assertEqual(await cmd._check_can_run(it),allowed)

    async def test_denial_is_private(self):
        it=Mock(guild_id=1,user=Mock(spec=discord.Member),response=AsyncMock())
        it.user.get_role.return_value=None
        cmd=self.bot.tree.get_command('version',guild=self.bot.configured_guild)
        with self.assertRaises(discord.app_commands.CheckFailure) as caught:
            await cmd._invoke_with_namespace(it,discord.app_commands.Namespace(it,{},[]))
        await self.bot.interaction_error(it,caught.exception)
        self.assertTrue(it.response.send_message.await_args.kwargs['ephemeral'])
