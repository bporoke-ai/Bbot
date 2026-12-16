"""Loopback integration test using the cached engine and a disposable profile."""
from pathlib import Path
import select
import socket
import struct
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import rakbot
from proxy_transport import ipv4_header, read_exact


# Synthetic server messages from the pinned RakNetProtocol and PacketBuilder.
COOKIE = bytes.fromhex("00000430 351234")
OPEN_REPLY = bytes.fromhex("00800700 07")
ACCEPTED = bytes.fromhex("01000700 0e")
INIT_GAME = bytes.fromhex("0180032004 0ba5ea0010") + bytes(52)
LOGIN_PROMPT = bytes.fromhex("02000540 1b26000d000000") + b'{"o":1,"r":1}'
LOGIN_ACK = bytes.fromhex("028004e0 1b260007000000") + b'{"t":0}'


@unittest.skipUnless((rakbot.ENGINE / "bot.py").is_file(), "requires cached PyRakBR (rakbot.prepare_engine())")
class ProxySessionTests(unittest.TestCase):
    def bound(self, kind, host="127.0.0.1", port=0):
        sock = socket.socket(socket.AF_INET, kind)
        self.addCleanup(sock.close)
        sock.settimeout(4)
        sock.bind((host, port))
        return sock

    def command(self, listener):
        tcp, _ = listener.accept()
        self.addCleanup(tcp.close)
        tcp.settimeout(3)
        self.assertEqual(read_exact(tcp, 4), b"\x05\x02\x00\x02")
        tcp.sendall(b"\x05\x02")
        self.assertEqual(read_exact(tcp, 13), b"\x01\x05alice\x05demo#")
        tcp.sendall(b"\x01\x00")
        return tcp, read_exact(tcp, 10)

    @staticmethod
    def stop_worker(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(3)
            except TimeoutExpired:
                process.kill()
                process.wait()

    def start_worker(self):
        listener = self.bound(socket.SOCK_STREAM, "127.0.0.2")
        listener.listen()
        game = self.bound(socket.SOCK_DGRAM)
        target = game.getsockname()
        proxy = f"socks5://alice:demo%23@127.0.0.2:{listener.getsockname()[1]}"
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with patch.object(rakbot, "DATA", Path(folder.name)):
            process, status = rakbot.launch(*target, "Demo_Profile", "existing", "example", proxy)
        self.addCleanup(self.stop_worker, process)

        http, command = self.command(listener)
        self.assertEqual(command, b"\x05\x01\x00\x01" + socket.inet_aton(target[0]) + b"\x00\x50")
        http.sendall(b"\x05\x00\x00\x01" + bytes(6))
        with http.makefile("rb") as stream:
            self.assertEqual(stream.readline(), b"GET / HTTP/1.1\r\n")
            for line in stream:
                if line == b"\r\n":
                    break
        http.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
        http.close()
        control, command = self.command(listener)
        self.assertEqual(command, b"\x05\x03\x00\x01" + bytes(6))
        return process, status, listener, control, game

    def test_no_direct_fallback_on_rejected_association(self):
        process, status, listener, control, game = self.start_worker()
        control.sendall(b"\x05\x07\x00\x01" + bytes(6))
        self.assertEqual(process.wait(4), 1)
        self.assertFalse(select.select([game, listener], [], [], 0)[0])
        report = rakbot.read_account(status)
        self.assertEqual(report["state"], "transport_error")
        self.assertEqual(report["failure"]["stage"], "UDP ASSOCIATE")
        self.assertIn("REP=7", report["failure"]["reason"])
        self.assertEqual(report["proxy_status"]["sent"], 0)
        self.assertNotIn("alice", status.read_text())

    def test_worker_login_via_multihomed_proxy(self):
        process, status, listener, control, game = self.start_worker()
        # Separate relay and control addresses, same negotiated UDP port.
        relay = self.bound(socket.SOCK_DGRAM)
        port = relay.getsockname()[1]
        reply = self.bound(socket.SOCK_DGRAM, "127.0.0.2", port)
        control.sendall(b"\x05\x00\x00\x03\x09localhost" + struct.pack("!H", port))

        # The fixture answers only the selected game endpoint. It cannot relay to other hosts.
        client = None
        header = ipv4_header(game.getsockname())

        def receive():
            nonlocal client
            packet, source = relay.recvfrom(4096)
            self.assertTrue(packet.startswith(header))
            if client is None:
                client = source
            self.assertEqual(source, client)
            return packet[len(header):]

        def respond(body):
            reply.sendto(header + body, client)

        self.assertEqual(receive(), b"\x04BR")
        respond(COOKIE)
        self.assertEqual(receive(), b"\x04BR")
        respond(OPEN_REPLY)
        self.assertTrue(receive())
        respond(ACCEPTED)
        self.assertTrue(receive())
        respond(INIT_GAME)
        respond(LOGIN_PROMPT)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and process.poll() is None:
            # No extra HTTP connection on a cookie, premature control channel
            # shutdown, or UDP sent straight to the game port.
            readable = select.select([listener, control, game, relay], [], [], 0.05)[0]
            self.assertFalse(set(readable) - {relay})
            if relay in readable:
                receive()
                if rakbot.read_account(status).get("state") == "logging_in":
                    respond(LOGIN_ACK)
            if rakbot.read_account(status).get("state") == "authenticated":
                break
        report = rakbot.read_account(status)
        self.assertEqual(report.get("state"), "authenticated", report.get("failure"))
        self.assertEqual(report["proxy_status"]["http"], 200)
        self.assertGreaterEqual(report["proxy_status"]["received"], 6)
        self.assertNotIn("alice", status.read_text())
        self.assertNotIn("demo", status.read_text())
