"""SOCKS5 for Bbot's IPv4 destinations. Shared by diagnostics and the game worker."""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv6Address, ip_address
import select
import socket
import struct
from urllib.parse import unquote, urlsplit


class ProxyError(OSError):
    """Only static descriptions and numeric SOCKS reply codes may reach the UI."""

    def __init__(self, stage, reason):
        self.stage = stage
        self.reason = reason
        super().__init__(f"{stage}: {reason}")


class ProxyTimeout(ProxyError):
    """A socket timed out before the current protocol step completed."""


class ProxyAuthError(ProxyError):
    """The proxy rejected the offered authentication, before any command."""


@dataclass(frozen=True)
class ProxyConfig:
    host: str
    port: int
    user: bytes = field(repr=False)
    password: bytes = field(repr=False)

    @property
    def has_auth(self):
        return bool(self.user or self.password)


def parse_proxy(url):
    parsed = urlsplit(url)
    if (parsed.scheme != "socks5" or not parsed.hostname or not parsed.port
            or parsed.path or parsed.query or parsed.fragment):
        raise ValueError("Invalid SOCKS5 URL")
    host = str(IPv4Address(parsed.hostname))
    user = unquote(parsed.username or "", errors="strict").encode("utf-8")
    password = unquote(parsed.password or "", errors="strict").encode("utf-8")
    if len(user) > 255 or len(password) > 255:
        raise ValueError("SOCKS5 credentials too long")
    return ProxyConfig(host, parsed.port, user, password)


def format_proxy_status(stats):
    prefix = "Повтор с указанием порта. " if stats.get("announced_port") else ""
    return (prefix + f"UDP отправлено {stats['sent']}, получено {stats['received']}, "
            f"отброшено {stats['dropped']}. HTTP — {stats['http']}")


def read_exact(sock, size):
    data = bytearray()
    while len(data) < size:
        part = sock.recv(size - len(data))
        if not part:
            raise ConnectionError("closed")
        data.extend(part)
    return bytes(data)


def _ipv4_address(address):
    return b"\x01" + socket.inet_aton(address[0]) + struct.pack("!H", address[1])


def ipv4_header(address):
    return bytes(3) + _ipv4_address(address)


def _negotiate(tcp, config):
    methods = b"\x00\x02" if config.has_auth else b"\x00"
    tcp.sendall(b"\x05" + bytes([len(methods)]) + methods)
    version, method = read_exact(tcp, 2)
    if version != 5 or method not in methods:
        raise ProxyAuthError("SOCKS5", "прокси не принял способ авторизации")
    if method == 2:
        user, password = config.user, config.password
        tcp.sendall(b"\x01" + bytes([len(user)]) + user + bytes([len(password)]) + password)
        if read_exact(tcp, 2) != b"\x01\x00":
            raise ProxyAuthError("SOCKS5", "прокси отклонил логин или пароль")


def _reply(tcp, stage):
    version, code, reserved, atyp = read_exact(tcp, 4)
    if version != 5 or reserved:
        raise ProxyError(stage, "некорректный ответ SOCKS5")
    if code:
        message = {2: "запрещено правилами прокси", 3: "сеть недоступна", 4: "узел недоступен",
                   5: "соединение отклонено", 7: "команда не поддерживается",
                   8: "тип адреса не поддерживается"}.get(code, "отказ прокси")
        raise ProxyError(stage, f"{message} (REP={code})")
    if atyp == 1:
        host = socket.inet_ntoa(read_exact(tcp, 4))
    elif atyp == 3:
        host = read_exact(tcp, read_exact(tcp, 1)[0]).decode("ascii")
        if not host or "\x00" in host:
            raise ProxyError(stage, "пустое или неверное имя узла")
    elif atyp == 4:
        host = socket.inet_ntop(socket.AF_INET6, read_exact(tcp, 16))
    else:
        raise ProxyError(stage, "неизвестный тип адреса")
    return host, struct.unpack("!H", read_exact(tcp, 2))[0]


@contextmanager
def tunnel(config, timeout, *, target=None, progress=None, udp_port=0):
    """CONNECT to target, or keep the UDP ASSOCIATE control channel open."""
    stage = "TCP-соединение"
    try:
        with socket.create_connection((config.host, config.port), timeout=timeout) as tcp:
            if progress:
                progress(stage)
            stage = "SOCKS5 / авторизация"
            _negotiate(tcp, config)
            if progress:
                progress(stage)
            if target is None:
                stage = "UDP ASSOCIATE"
                tcp.sendall(b"\x05\x03\x00" + _ipv4_address(("0.0.0.0", udp_port)))
            else:
                stage = "SOCKS5 CONNECT"
                tcp.sendall(b"\x05\x01\x00" + _ipv4_address(target))
            # Allow more time for a slow proxy to answer the retried command.
            # Keep the normal timeout for TCP setup and authentication.
            if udp_port:
                tcp.settimeout(timeout * 2)
            bound = _reply(tcp, stage)
            if target is not None:
                stage = "HTTP после CONNECT"
            yield tcp, bound
    except ProxyError:
        raise
    except TimeoutError as exc:
        raise ProxyTimeout(stage, "истекло время ожидания ответа") from exc
    except ConnectionRefusedError as exc:
        raise ProxyError(stage, "прокси отклонил подключение") from exc
    except ConnectionError as exc:
        raise ProxyError(stage, "прокси закрыл соединение") from exc
    except (OSError, ValueError) as exc:
        raise ProxyError(stage, type(exc).__name__) from exc


def relay_endpoint(bound, peer):
    """Wildcard or internal addresses behind a public NAT refer to the SOCKS peer."""
    host, port = bound
    if not port:
        raise ProxyError("UDP ASSOCIATE", "прокси вернул нулевой порт")
    try:
        ip = ip_address(host)
    except ValueError:
        ip = IPv4Address(socket.gethostbyname(host))
    if isinstance(ip, IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_multicast:
        raise ProxyError("UDP ASSOCIATE", "недопустимый адрес ретранслятора")
    if ip.is_unspecified or (IPv4Address(peer).is_global and not ip.is_global):
        return peer, port
    return str(ip), port


class SocksUDP:
    """Non-blocking datagrams for one destination while the control socket lives."""

    def __init__(self, config, target, timeout=5, *, announce_port=False):
        self.announce_port = announce_port
        self.config = config
        self.target = target
        self.timeout = timeout
        self.header = ipv4_header(target)
        # Some relays encode the same IPv4 as a numeric domain or IPv4-mapped IPv6.
        host = target[0].encode("ascii")
        self._headers = (self.header,
                         b"\0\0\0\3" + bytes([len(host)]) + host + self.header[-2:],
                         b"\0\0\0\4" + bytes(10) + b"\xff\xff" + self.header[4:])
        self._sockets = ExitStack()
        self.tcp = self.udp = None
        self.sent = self.received = self.dropped = 0

    def connect(self, progress=None):
        if self.udp is not None:
            return True
        try:
            return self._connect(progress)
        except ProxyTimeout as exc:
            if self.announce_port or exc.stage != "UDP ASSOCIATE":
                raise
            # No reply to the wildcard request. Its TCP stream is already
            # closed. Never retry an explicit refusal or an auth failure.
            self.announce_port = True
            if progress:
                progress("Повтор UDP ASSOCIATE с указанием порта после тайм-аута")
            return self._connect(progress)

    def _connect(self, progress):
        with ExitStack() as sockets:
            # RFC 1928: an unknown source is all zeroes. Some relays need the
            # actual client port. Reserve it before the request, keep that socket.
            udp = None
            port = 0
            if self.announce_port:
                udp = sockets.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                udp.bind(("0.0.0.0", 0))
                port = udp.getsockname()[1]
            tcp, bound = sockets.enter_context(tunnel(self.config, self.timeout, progress=progress, udp_port=port))
            peer = tcp.getpeername()[0]
            self.relay = relay_endpoint(bound, peer)
            if self.relay == self.target:
                raise ProxyError("UDP ASSOCIATE", "адрес ретранслятора совпал с адресом сервера")
            family = socket.AF_INET6 if ":" in self.relay[0] else socket.AF_INET
            if family == socket.AF_INET6:
                if udp is not None:
                    udp.close()
                udp = sockets.enter_context(socket.socket(family, socket.SOCK_DGRAM))
                udp.bind(("::", port))
            elif udp is None:
                udp = sockets.enter_context(socket.socket(family, socket.SOCK_DGRAM))
                udp.bind((tcp.getsockname()[0], 0))
            udp.setblocking(False)
            # Multi-homed relays can reply from the control IP at the negotiated port.
            self._sources = {self.relay, (peer, self.relay[1])}
            self._sockets = sockets.pop_all()
            self.tcp = tcp
            self.udp = udp
        if progress:
            progress("UDP ASSOCIATE")
        return True

    @property
    def silent(self):
        return self.sent > 0 and self.received == 0 and self.dropped == 0

    def send(self, data):
        if self.udp is None:
            raise ProxyError("UDP ASSOCIATE", "соединение закрыто")
        try:
            if not self.received and select.select([self.tcp], [], [], 0)[0]:
                if not self.tcp.recv(1, socket.MSG_PEEK):
                    raise ProxyError("UDP ASSOCIATE", "прокси закрыл управляющее соединение")
            self.udp.sendto(self.header + data, self.relay)
        except ProxyError:
            raise
        except OSError as exc:
            raise ProxyError("UDP", type(exc).__name__) from exc
        self.sent += 1

    def recv(self, buffer_size=4096):
        if self.udp is None:
            return None
        try:
            packet, sender = self.udp.recvfrom(buffer_size + 22)
        except BlockingIOError:
            return None
        if sender[:2] in self._sources:
            for header in self._headers:
                if packet.startswith(header):
                    self.received += 1
                    return packet[len(header):]
        self.dropped += 1
        return None

    def close(self):
        self._sockets.close()
        self.tcp = self.udp = None
