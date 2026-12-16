"""Worker-only adapter for the pinned PyRakBR session and network."""
from pathlib import Path

from core.http_ping import HttpPrePing
from samp.proxy import ProxyManager

from proxy_transport import ProxyAuthError, ProxyError, ProxyTimeout, SocksUDP, format_proxy_status, parse_proxy, tunnel


# PyRakBR's Bot does not pass http_server_names to SampSession. Keep the
# revision's list outside the engine cache so old installations get it too.
SERVER_LIST = Path(__file__).resolve().parent / "vendor" / "PyRakBR" / "server_ips.txt"


def http_code(response):
    parts = response.split(None, 2)
    if response.startswith(b"HTTP/") and len(parts) > 1 and len(parts[1]) == 3 and parts[1].isdigit():
        return int(parts[1])
    return None


class GamePrePing(HttpPrePing):
    ok = False

    def __init__(self, session):
        previous = session.http_pre_ping
        names = dict(previous.server_names)
        if session.server_port == 5125:
            names.update(line.split(":", 1) for line in SERVER_LIST.read_text(encoding="ascii").splitlines())
        super().__init__(session, enabled=previous.enabled, port=previous.port, timeout=previous.timeout,
                         host_suffix=previous.host_suffix, server_names=names)


class DirectPrePing(GamePrePing):
    status = "нет ответа"

    def ping(self, reason=""):
        # In the pinned engine only the network thread (cookie) calls this
        # without an attempt number. Never block it waiting for a second GET.
        if reason == "before OPEN_CONNECTION_REQUEST":
            return self.ok
        self.ok = super().ping(reason)
        return self.ok

    def _request_direct(self, host, request):
        try:
            response = super()._request_direct(host, request)
        except OSError as exc:
            self.status = type(exc).__name__
            raise
        self.status = http_code(response) or ("получен ответ" if response else "нет ответа")
        return response


class ProxyPrePing(GamePrePing):
    """Do HTTP once, before opening UDP, never in the UDP receive thread."""

    def prepare(self):
        self.reset_session()
        self.ok = super().ping(reason="before UDP ASSOCIATE")

    def ping(self, reason=""):
        # PyRakBR calls this on every attempt and synchronously on a server cookie.
        return self.ok

    def _request_direct(self, host, request):
        raise ProxyError("HTTP", "прямое подключение запрещено")


class GameProxy(ProxyManager):
    def __init__(self, bot, url):
        super().__init__(bot.session)
        try:
            self.config = parse_proxy(url)
        except ValueError as exc:
            raise ProxyError("SOCKS5", "неверный адрес или данные авторизации") from exc
        self.detected_type = self.last_detected_type = "socks5"
        self.transport = None
        self.announce_port = False
        self.http_error = None
        self.http_code = None
        self.session._proxy_required = True
        self.session.proxy = self
        bot.network.set_proxy_manager(self)
        self.session.http_pre_ping = ProxyPrePing(self.session)

    def create_transport(self, target_host, target_port):
        target = (target_host, target_port)
        if self.transport is not None and self.transport.udp is not None:
            if target == self.transport.target:
                return self.transport
            self.transport.close()
        # Some proxies limit simultaneous TCP connections. Finish CONNECT before
        # keeping the control channel for UDP ASSOCIATE open for the whole session.
        self.transport = None
        if self.announce_port and isinstance(self.http_error, ProxyTimeout):
            self.session.http_pre_ping.timeout = min(10, self.session.http_pre_ping.timeout * 2)
        self.http_error = self.http_code = None
        self.session.http_pre_ping.prepare()
        # The engine treats HTTP as optional. A rejected SOCKS login, however,
        # applies to the control connection as well. Do not send the password twice.
        if isinstance(self.http_error, ProxyAuthError):
            raise self.http_error
        self.transport = SocksUDP(self.config, target, announce_port=self.announce_port)
        return self.transport

    def tcp_request(self, target_host, target_port, payload, timeout=5, recv_size=4096):
        try:
            with tunnel(self.config, timeout, target=(target_host, target_port)) as (tcp, _):
                tcp.sendall(payload)
                response = tcp.recv(recv_size)
                self.http_code = http_code(response)
                return response
        except ProxyError as exc:
            self.http_error = exc
            raise

    def snapshot(self):
        udp = self.transport
        if udp is None:
            return {}
        http = self.http_code or ("получен ответ" if self.session.http_pre_ping.ok else str(self.http_error or "нет ответа"))
        return {"http": http, "sent": udp.sent, "received": udp.received, "dropped": udp.dropped,
                "announced_port": udp.announce_port}

    def timeout_reason(self):
        stats = self.snapshot()
        if not stats:
            return "Нет ответа от сервера через SOCKS5"
        if self.transport.silent:
            return "Нет UDP-ответа от игры. " + format_proxy_status(stats)
        return "Сервер не подтвердил подключение через SOCKS5. " + format_proxy_status(stats)

    def close(self):
        if self.transport is not None:
            self.transport.close()
