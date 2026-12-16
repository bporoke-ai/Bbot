"""Use the pinned HTTP builder with fake sockets, never connect to a game server."""
from contextlib import ExitStack, redirect_stdout
from io import StringIO
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import rakbot


@unittest.skipUnless((rakbot.ENGINE / "bot.py").is_file(), "requires cached PyRakBR")
class GameHTTPTests(unittest.TestCase):
    def setUp(self):
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        contexts.enter_context(patch.dict(sys.modules))
        contexts.enter_context(patch.object(sys, "path", [str(rakbot.ENGINE), *sys.path]))
        contexts.enter_context(redirect_stdout(StringIO()))
        import game_proxy
        self.adapter = game_proxy
        self.session = SimpleNamespace(server_ip="80.66.82.36", server_port=5125, proxy=None)
        self.session.http_pre_ping = game_proxy.HttpPrePing(self.session)
        self.tcp = MagicMock()
        self.tcp.__enter__.return_value = self.tcp
        self.tcp.recv.return_value = b"HTTP/1.1 200 OK\r\n\r\n"

    def test_direct_host_and_cookie_do_not_repeat_http(self):
        ping = self.adapter.DirectPrePing(self.session)
        with patch("socket.create_connection", return_value=self.tcp) as dial:
            self.assertTrue(ping.ping("before OPEN_CONNECTION_REQUEST 1/5"))
            self.assertTrue(ping.ping("before OPEN_CONNECTION_REQUEST"))
        dial.assert_called_once_with(("80.66.82.36", 80), timeout=5)
        self.tcp.sendall.assert_called_once()
        self.assertIn(b"\r\nHost: vladimir.blackrussia.online\r\n", self.tcp.sendall.call_args.args[0])
        self.assertEqual(ping.status, 200)

    def test_proxy_routes_to_selected_ip_with_game_host_header(self):
        bot = SimpleNamespace(session=self.session, network=MagicMock())
        proxy = self.adapter.GameProxy(bot, "socks5://127.0.0.1:10000")
        self.tcp.recv.side_effect = [b"\x05\x00", b"\x05\x00\x00\x01", bytes(4), bytes(2), b"HTTP/1.1 200 OK\r\n"]
        with patch("socket.create_connection", return_value=self.tcp) as dial:
            proxy.create_transport("80.66.82.36", 5125)
        dial.assert_called_once_with(("127.0.0.1", 10000), timeout=5)
        self.assertEqual(self.tcp.sendall.call_args_list[1].args[0], b"\x05\x01\x00\x01\x50\x42\x52\x24\x00\x50")
        self.assertIn(b"\r\nHost: vladimir.blackrussia.online\r\n", self.tcp.sendall.call_args.args[0])
        self.assertEqual(proxy.http_code, 200)

    def test_unlisted_server_keeps_ip_host(self):
        self.session.server_ip = "192.0.2.135"
        ping = self.adapter.DirectPrePing(self.session)
        with patch("socket.create_connection", return_value=self.tcp):
            ping.ping("before OPEN_CONNECTION_REQUEST 1/5")
        self.assertIn(b"\r\nHost: 192.0.2.135\r\n", self.tcp.sendall.call_args.args[0])
