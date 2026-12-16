"""One-shot SOCKS5 UDP diagnostic; local fixture never exposes a public relay."""
import secrets
from contextlib import closing
import select
import socket
import struct
import threading
import time

from proxy_transport import ProxyError, SocksUDP, ipv4_header, parse_proxy, read_exact

TIMEOUT = 4


def check_proxy(url, target, payload, validate):
    lines = []
    stage = "Конфигурация"
    try:
        with closing(SocksUDP(parse_proxy(url), target, TIMEOUT)) as transport:
            transport.connect(lambda step: lines.append(f"✅ {step}"))
            stage = "UDP-запрос и ответ"
            start = time.monotonic()
            transport.send(payload)
            while True:
                remaining = TIMEOUT - (time.monotonic() - start)
                if remaining <= 0 or not select.select([transport.udp], [], [], remaining)[0]:
                    raise TimeoutError()
                reply = transport.recv()
                if reply is not None and validate(reply):
                    elapsed = (time.monotonic() - start) * 1000
                    lines.append(f"✅ {stage}: {elapsed:.0f} мс")
                    break
    except ProxyError as exc:
        lines.append(f"❌ {exc}")
    except (OSError, ValueError) as exc:
        lines.append(f"❌ {stage}: {type(exc).__name__}")
    return lines


def local_test():
    """One client, one UDP destination, loopback only, sockets close after test."""
    with socket.socket() as listener, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as relay, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as echo:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        relay.bind(("127.0.0.1", 0))
        echo.bind(("127.0.0.1", 0))
        for sock in (listener, relay, echo):
            sock.settimeout(TIMEOUT)
        target = echo.getsockname()
        payload = secrets.token_bytes(16)

        def fixture():
            try:
                tcp, _ = listener.accept()
                with tcp:
                    tcp.settimeout(TIMEOUT)
                    if read_exact(tcp, 3) != b"\x05\x01\x00":
                        return
                    tcp.sendall(b"\x05\x00")
                    if read_exact(tcp, 10) != b"\x05\x03\x00\x01" + b"\x00" * 6:
                        return
                    tcp.sendall(b"\x05\x00\x00\x01" + socket.inet_aton("127.0.0.1") + struct.pack("!H", relay.getsockname()[1]))
                    packet, client = relay.recvfrom(1024)
                    if packet != ipv4_header(target) + payload:
                        return
                    relay.sendto(packet[10:], target)
                    request, sender = echo.recvfrom(1024)
                    echo.sendto(request, sender)
                    reply, sender = relay.recvfrom(1024)
                    if sender == target:
                        relay.sendto(ipv4_header(target) + reply, client)
            except OSError:
                pass

        thread = threading.Thread(target=fixture, daemon=True)
        thread.start()
        try:
            return check_proxy(f"socks5://127.0.0.1:{listener.getsockname()[1]}", target, payload, lambda data: data == payload)
        finally:
            thread.join(timeout=TIMEOUT + 1)


def configured_test(url):
    # Single ordinary DNS query to a public recursive resolver, no game traffic.
    transaction = secrets.token_bytes(2)
    query = transaction + b"\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x07example\x03com\x00\x00\x01\x00\x01"
    return check_proxy(url, ("1.1.1.1", 53), query, lambda data: len(data) >= 12 and data[:2] == transaction and bool(data[2] & 0x80))


if __name__ == "__main__":
    print("\n".join(local_test()))
