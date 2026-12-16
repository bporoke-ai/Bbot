"""Telegram supervisor tests with no network activity or real accounts."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

import rakbot
from test_cbt_group import load_handlers


URL = "socks5://alice:p%40ss@1.1.1.1:1080"


class ProxyStartTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.m = load_handlers()
        self.m.resource_snapshot = Mock(return_value=None)
        self.m.asyncio = NS(get_running_loop=asyncio.get_running_loop,
                            to_thread=AsyncMock(side_effect=lambda fn, *args: fn(*args)))
        self.shared = dict(batch="test", bots={}, stop_launch=False, reg=None)
        self.progress = NS(text="", edit_text=AsyncMock())
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.status = Path(self.temp.name) / "status.json"
        self.process = Mock()
        self.process.poll.return_value = 1
        self.process.returncode = 1
        self.real_launch = rakbot.launch
        self.launch = Mock(return_value=(self.process, self.status))
        started = patch.object(rakbot, "launch", self.launch)
        started.start()
        self.addCleanup(started.stop)

    def test_settings_validate_the_same_credentials_as_the_worker(self):
        self.assertEqual(self.m.normalize_proxy(URL), URL)
        self.assertEqual(self.m.normalize_proxy("1.1.1.1:1080"), "socks5://1.1.1.1:1080")
        for url in ("127.0.0.1:80", "10.0.0.1:1080", "224.0.0.1:80", "https://1.1.1.1:8080",
                    "1.1.1.1:0", URL + "/bad", "socks5://user:" + "я"*128 + "@1.1.1.1:1080"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.m.normalize_proxy(url)

    async def test_proxy_settings_no_longer_offer_or_run_probes(self):
        self.m.load_settings = Mock(return_value={"proxy": True, "proxy_address": URL})
        self.m.show_screen = AsyncMock()
        self.m.allowed = Mock(return_value=True)
        ctx = NS(user_data={}, bot_data=self.shared)
        query = NS(answer=AsyncMock())
        update = NS(callback_query=query, effective_chat=NS(type="private"))
        await self.m.show_settings(update, ctx)
        rows = self.m.show_screen.await_args.kwargs["reply_markup"]
        actions = {action for row in rows for _, action in row}
        self.assertIn("settings:proxy", actions)
        self.assertIn("settings:proxy_address", actions)
        for action in ("settings:proxy_check", "settings:proxy_local"):
            self.assertNotIn(action, actions)
            query.data = action  # Old Telegram messages can still contain these buttons.
            await self.m.button_callback(update, ctx)
        self.m.asyncio.to_thread.assert_not_awaited()
        self.launch.assert_not_called()

    async def test_start_uses_actual_worker_instead_of_requiring_public_dns(self):
        self.status.write_text('{"state":"authenticated"}')
        self.process.poll.return_value = None
        await self.m.run_batch(self.shared, [("Demo_Test", "example")], "192.0.2.9", 5125,
                               "existing", self.progress, proxy=URL)
        self.m.asyncio.to_thread.assert_awaited_once()
        self.assertEqual(self.launch.call_args.args[5], URL)
        self.assertTrue(self.shared["bots"][1]["proxy"])
        self.assertNotIn(URL, str(self.progress.edit_text.await_args_list))

    async def test_exit_before_first_poll_stops_queue_with_the_failure(self):
        for code, stage in (("transport_error", "UDP ASSOCIATE"),
                            ("handshake_timeout", "open_connection_reply")):
            with self.subTest(stage=stage):
                self.launch.reset_mock()
                self.status.write_text(json.dumps(dict(state=code, failure=dict(
                    code=code, stage=stage, reason="example reason"))))
                await self.m.run_batch(self.shared, [("Demo_Test", None), ("Demo_Next", None)],
                                       "192.0.2.9", 5125, "auto", self.progress, proxy=URL)
                self.launch.assert_called_once()
                header = self.progress.edit_text.await_args.args[0]
                self.assertIn(stage, header)
                self.assertIn("example reason", header)
                self.assertNotIn("alice", header)

    async def test_levelup_does_not_retry_rejected_proxy_credentials(self):
        self.status.write_text(json.dumps(dict(state="transport_error", failure=dict(
            code="transport_error", stage="SOCKS5", reason="прокси отклонил логин или пароль"))))
        for story in (True, False):
            self.launch.reset_mock()
            info = dict(story=story, restarts=0)
            chat = NS(send_message=AsyncMock())
            await self.m.run_levelup(self.shared, chat, 1, "192.0.2.9", 5125,
                                     "Demo_Test", "example", URL, info)
            self.launch.assert_called_once()
            self.assertEqual(self.launch.call_args.args[5], URL)
            self.assertTrue(info["fatal"])
            self.assertIn("отклонил", chat.send_message.await_args.args[0])
            self.assertNotIn("alice", chat.send_message.await_args.args[0])

    def test_cbt_and_direct_launch_clear_inherited_proxy_credentials(self):
        with patch.dict(rakbot.os.environ, {"_BBOT_WORKER_PROXY": URL}), \
                patch.object(rakbot, "DATA", Path(self.temp.name)), \
                patch.object(rakbot, "prepare_engine", return_value=self.temp.name), \
                patch.object(rakbot.subprocess, "Popen") as spawn:
            for cbt, proxy in ((False, None), (True, URL), (False, URL)):
                self.real_launch("80.66.82.19", 7030, "Demo_Test", "auto", proxy=proxy, cbt2=cbt)
                env = spawn.call_args.kwargs["env"]
                self.assertEqual(env.get("_BBOT_WORKER_PROXY"), None if cbt else proxy)
                self.assertNotIn("alice", str(spawn.call_args.args))

    async def test_initial_story_timeout_has_full_diagnostics_and_no_story_restart(self):
        reason = "Сервер не подтвердил подключение через SOCKS5."
        details = dict(state="handshake_timeout", failure=dict(
            code="handshake_timeout", stage="open_connection_reply", reason=reason))
        self.status.write_text(json.dumps(details))
        info = dict(story=True, restarts=0)
        chat = NS(send_message=AsyncMock())
        await self.m.run_levelup(self.shared, chat, 1, "192.0.2.9", 5125,
                                 "Demo_Test", "example", URL, info)
        self.launch.assert_called_once()
        self.assertIn("Вход не состоялся", chat.send_message.await_args.args[0])
        self.assertIn(reason, self.m.format_story_log(1, info, details, False))
