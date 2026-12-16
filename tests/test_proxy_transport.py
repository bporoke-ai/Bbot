"""SOCKS5 wire tests. No external network or saved settings."""
from contextlib import closing
from io import BytesIO
import unittest
from unittest.mock import MagicMock, patch

from proxy_check import check_proxy
from proxy_transport import ProxyError, SocksUDP, ipv4_header, parse_proxy, relay_endpoint, tunnel


URL = "socks5://alice:p%40ss%23@1.1.1.1:1080"
TARGET = ("192.0.2.9", 5125)
RELAY = ("8.8.8.8", 8123)


def control(reply):
    # A TCP stream may return just one byte, even for the method selection.
    tcp = MagicMock()
    tcp.__enter__.return_value = tcp
    tcp.recv.side_effect = lambda n, stream=BytesIO(reply): stream.read(min(n, 1))
    tcp.getpeername.return_value = ("1.1.1.1", 1080)
    tcp.getsockname.return_value = ("127.0.0.1", 10000)
    return tcp


class SocksTests(unittest.TestCase):
    def test_connect_with_auth_and_fragmented_domain_reply(self):
        tcp = control(b"\x05\x02\x01\x00\x05\x00\x00\x03\x09localhost\x00\x50")
        config = parse_proxy(URL)
        self.assertNotIn("p@ss#", repr(config))
        with patch("socket.create_connection", return_value=tcp) as dial:
            with tunnel(config, 4, target=TARGET) as (sock, bound):
                self.assertIs(sock, tcp)
                self.assertEqual(bound, ("localhost", 80))
                tcp.__exit__.assert_not_called()
        dial.assert_called_once_with(("1.1.1.1", 1080), timeout=4)
        tcp.__exit__.assert_called_once()
        self.assertEqual([args.args[0] for args in tcp.sendall.call_args_list],
                         [b"\x05\x02\x00\x02", b"\x01\x05alice\x05p@ss#",
                          b"\x05\x01\x00\x01\xc0\x00\x02\x09\x14\x05"])

    def test_bad_replies_close_control_and_never_echo_credentials(self):
        for response, error in [
            (b"\x05\x02\x01\x01", "логин или пароль"),
            (b"\x05\xff", "способ авторизации"),
            (b"\x05", "закрыл соединение"),
            (b"\x05\x00\x05\x07\x00\x01", "REP=7"),
            (b"\x05\x00\x05\x00\x00\x01" + bytes(6), "нулевой порт"),
            (b"\x05\x00\x05\x00\x00\x03\x00", "имя узла"),
            (b"\x05\x00\x05" + ipv4_header(RELAY)[1:], "совпал"),
        ]:
            tcp = control(response)
            with self.subTest(error=error), patch("socket.create_connection", return_value=tcp), \
                    patch("socket.socket") as datagram:
                message = check_proxy(URL, RELAY, b"test", bool)[-1]
                self.assertIn(error, message)
                self.assertNotIn("alice", message)
                self.assertNotIn("p@ss#", message)
                tcp.__exit__.assert_called_once()
                datagram.assert_not_called()

    def test_public_proxy_with_unspecified_or_internal_relay(self):
        for host in ("0.0.0.0", "::", "10.2.3.4", "127.0.0.1", "192.168.1.3", "100.64.0.1"):
            self.assertEqual(relay_endpoint((host, 8000), "1.1.1.1"), ("1.1.1.1", 8000))
        self.assertEqual(relay_endpoint(RELAY, "1.1.1.1"), RELAY)
        self.assertEqual(relay_endpoint(("::ffff:8.8.8.8", 8123), "1.1.1.1"), RELAY)
        with self.assertRaises(ProxyError):
            relay_endpoint(("239.0.0.1", 123), "1.1.1.1")

    def test_only_expected_relay_port_and_inner_source_are_accepted(self):
        header = ipv4_header(TARGET)
        tcp = control(b"\x05\x00\x05\x00\x00" + ipv4_header(RELAY)[3:])
        udp = MagicMock()
        udp.__enter__.return_value = udp
        with patch("socket.create_connection", return_value=tcp) as dial, \
                patch("socket.socket", return_value=udp), patch("select.select", return_value=([], [], [])), \
                closing(SocksUDP(parse_proxy(URL), TARGET)) as transport:
            transport.connect()
            transport.connect()  # Network.connect must reuse the prepared association.
            dial.assert_called_once()
            tcp.__exit__.assert_not_called()
            transport.send(b"request")
            udp.sendto.assert_called_once_with(header + b"request", RELAY)
            for packet, address in [(header, ("8.8.8.8", 9000)), (header, ("9.9.9.9", 8123)),
                                    (ipv4_header((TARGET[0], 9999)), RELAY), (header[:5], RELAY),
                                    (b"\0\0\1" + header[3:], RELAY)]:
                udp.recvfrom.return_value = packet + b"wrong", address
                self.assertIsNone(transport.recv())
            for prefix in (header, b"\0\0\0\3\x09192.0.2.9" + header[-2:],
                           b"\0\0\0\4" + bytes(10) + b"\xff\xff" + header[4:]):
                udp.recvfrom.return_value = prefix + b"valid", ("1.1.1.1", 8123)
                self.assertEqual(transport.recv(), b"valid")
            self.assertEqual((transport.sent, transport.received, transport.dropped), (1, 3, 5))
        tcp.__exit__.assert_called_once()
        udp.__exit__.assert_called_once()

    def test_closed_control_stops_before_udp_send(self):
        tcp = control(b"\x05\x00\x05\x00\x00" + ipv4_header(RELAY)[3:])
        with patch("socket.create_connection", return_value=tcp), patch("socket.socket") as make_udp, \
                patch("select.select", return_value=([tcp], [], [])), \
                closing(SocksUDP(parse_proxy(URL), TARGET)) as transport:
            transport.connect()
            tcp.recv.side_effect = None
            tcp.recv.return_value = b""
            with self.assertRaisesRegex(ProxyError, "управляющее"):
                transport.send(b"never")
            make_udp.return_value.__enter__.return_value.sendto.assert_not_called()

    def test_timeout_after_connect_is_http_not_socks(self):
        tcp = control(b"\x05\x00\x05\x00\x00\x01" + bytes(6))
        with patch("socket.create_connection", return_value=tcp), self.assertRaises(ProxyError) as error:
            with tunnel(parse_proxy(URL), 4, target=TARGET):
                raise TimeoutError
        self.assertEqual(error.exception.stage, "HTTP после CONNECT")

    def test_associate_timeout_reopens_control_with_reserved_source_port(self):
        first = control(b"")
        first.recv.side_effect = [b"\x05\x00", TimeoutError()]
        second = control(b"\x05\x00\x05\x00\x00" + ipv4_header(RELAY)[3:])
        udp = MagicMock()
        udp.__enter__.return_value = udp
        udp.getsockname.return_value = ("0.0.0.0", 12345)
        with patch("socket.create_connection", side_effect=[first, second]) as dial, \
                patch("socket.socket", return_value=udp), patch("select.select", return_value=([], [], [])), \
                closing(SocksUDP(parse_proxy(URL), TARGET)) as transport:
            transport.connect()
            self.assertEqual(dial.call_count, 2)
            first.__exit__.assert_called_once()
            self.assertEqual(first.sendall.call_args.args[0], b"\x05\x03\x00\x01" + bytes(6))
            self.assertEqual(second.sendall.call_args.args[0], b"\x05\x03\x00\x01" + bytes(4) + b"\x30\x39")
            self.assertTrue(transport.announce_port)
            transport.send(b"test")
            udp.sendto.assert_called_once_with(ipv4_header(TARGET) + b"test", RELAY)
        second.__exit__.assert_called_once()
        udp.__exit__.assert_called_once()

    def test_manual_check_stops_after_second_associate_timeout(self):
        sockets = [control(b""), control(b"")]
        for tcp in sockets:
            tcp.recv.side_effect = [b"\x05\x00", TimeoutError()]
        with patch("socket.create_connection", side_effect=sockets) as dial, patch("socket.socket") as make_udp:
            make_udp.return_value.__enter__.return_value.getsockname.return_value = ("0.0.0.0", 12345)
            lines = check_proxy(URL, TARGET, b"test", bool)
        self.assertEqual(dial.call_count, 2)
        self.assertIn("UDP ASSOCIATE: истекло время", lines[-1])
        self.assertNotIn("alice", str(lines))
        for tcp in sockets:
            tcp.__exit__.assert_called_once()

    def test_manual_udp_test_retries_only_on_silence(self):
        for dropped, attempts in [(0, 2), (1, 1)]:
            with self.subTest(dropped=dropped), patch("proxy_check.SocksUDP") as make, \
                    patch("proxy_check._probe", side_effect=[None, 50.0]):
                probe = make.return_value
                probe.received = 0
                probe.dropped = dropped
                probe.announce_port = False
                probe.silent = not dropped
                lines = check_proxy(URL, TARGET, b"test", bool, retry_silent=True)
                self.assertEqual(make.call_count, attempts)
                self.assertEqual(probe.close.call_count, attempts)
                if dropped:
                    self.assertIn("отброшено 1", lines[-1])
                else:
                    self.assertTrue(make.call_args.kwargs["announce_port"])
                    self.assertIn("50 мс", lines[-1])
