"""Black Russia CBT2 / test-server handshake, HTTP whitelist, and device telemetry.

Verified against official Android client `com.br.cbt2` v16.120.0 (build 1630):
1. HTTP Anti-DDoS whitelist (`ddos: 1`):
   Before RakNet UDP connect, client sends `GET / HTTP/1.1` with
   `Host: <server>.blackrussia.online` (for CBT2 `80.66.82.19:7030` —
   `Host: red.blackrussia.online`).
2. `RPC_CLIENT_JOIN` (`RPC 67`) 10-byte header (`<IBIB`):
   `challenge(u32), platform(u8), version(u32), fingerprint(u8)` followed by
   `[u8 nick_len][nick]`.
   - Android (`platform = 1`): `challenge = server_challenge ^ 0xFE1` (`1804290694`
     for default `0x6B8B4567`), `version = 1630` -> `864A8B6B015E06000000`.
   - Platform 2 (`platform = 2`): `challenge = server_challenge ^ 0xFE0` (`1804290695`
     for default `0x6B8B4567`), `version = 1547` -> `874A8B6B020B06000000`.
3. Post-auth device telemetry:
   When server sends `screenId=99` (`{}`), client responds on `screenId=38`
   (`InterfaceID.AUTH`) with `{"t": 9, ...}` device identifiers.
"""
import base64
import fcntl
import hashlib
import os
import re
import socket
import struct
import threading
import time
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / ".bbot"

VERSION_URL = ("https://github.com/unfortprojects/brvercheck/raw/"
               "refs/heads/main/versions/cbt2.txt")
CACHE = DATA / "br_version.txt"
CACHE_TTL = 15 * 60
DEFAULT_SERVER_CHALLENGE = 0x6B8B4567
PROD_CLIENT_VERSION = 1547
CBT2_CLIENT_VERSION = 1630
FALLBACK = CBT2_CLIENT_VERSION
OVERRIDE = DATA / "br_version_override.txt"

# Servers that verify the client build against CBT2 / brvercheck AND must always
# connect directly without proxy interaction even if proxies are enabled.
VERSION_ENDPOINTS = {
    ("80.66.82.19", 7040),
    ("80.66.82.19", 7030),
    ("185.169.134.21", 5125),
    ("185.169.134.20", 5125),
}
NO_PROXY_ENDPOINTS = frozenset(VERSION_ENDPOINTS)

CBT_SERVER_HOSTS = {
    "80.66.82.19": "RED",
    "185.169.134.20": "RED",
    "185.169.134.21": "RED",
}

_FALLBACK_SERVER_IPS = {
    "80.66.82.46": "RED",
    "80.66.82.51": "BRATSK",
    **CBT_SERVER_HOSTS,
}
_SERVER_IPS_CACHE = {}
_SERVER_IPS_LOCK = threading.Lock()

_ANDROID_USER_AGENTS = (
    "Dalvik/2.1.0 (Linux; U; Android 15; SM-S918B Build/AP3A.240905.015.A2)",
    "Dalvik/2.1.0 (Linux; U; Android 14; Pixel 8 Build/AP2A.240905.003)",
    "Dalvik/2.1.0 (Linux; U; Android 14; SM-A546E Build/UP1A.231005.007)",
    "Dalvik/2.1.0 (Linux; U; Android 14; 2312DRA50G Build/UKQ1.231003.002)",
    "Dalvik/2.1.0 (Linux; U; Android 13; SM-G991B Build/TP1A.220624.014)",
    "Dalvik/2.1.0 (Linux; U; Android 13; 2201116SG Build/TKQ1.221114.001)",
    "Dalvik/2.1.0 (Linux; U; Android 12; M2102J20SG Build/SKQ1.211006.001)",
)

JOIN_BUILD_OFFSET = 5  # LE uint32 right after 4-byte challenge and 1-byte platform

VARIANT_COUNTER = DATA / "join_variant.txt"
VARIANT_PIN = DATA / "join_variant_pin.txt"
_PIN_PREFIX = "v2:"


def is_direct_only_endpoint(ip, port):
    """True when `ip:port` is one of the 4 CBT/test servers exempt from proxies."""
    try:
        return (str(ip).strip(), int(port)) in NO_PROXY_ENDPOINTS
    except (TypeError, ValueError):
        return False


def is_version_endpoint(ip, port):
    """True when endpoint is a CBT2 / version-checking server."""
    host = str(ip).strip()
    port_num = int(port)
    return (host, port_num) in VERSION_ENDPOINTS or port_num != 5125


def override_value():
    """Manual numeric build code from `.bbot/br_version_override.txt`, or None."""
    try:
        text = OVERRIDE.read_text().strip().casefold()
    except OSError:
        return None
    if not text or text in ("auto", "авто"):
        return None
    try:
        value = int(text)
    except ValueError:
        return None
    return value if 1000 <= value <= 999999 else None


def set_override(text):
    """Save manual build version (1000..999999) or reset to auto (None/«auto»)."""
    cleaned = str(text or "").strip()
    OVERRIDE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if cleaned.casefold() in ("", "auto", "авто"):
        try:
            OVERRIDE.unlink()
        except OSError:
            pass
        return None
    value = int(cleaned)
    if not 1000 <= value <= 999999:
        raise ValueError(value)
    OVERRIDE.write_text(str(value))
    return value


def build_join_header(version, platform=1, server_challenge=None, fingerprint=0):
    """Pack the exact 10-byte Black Russia `RPC_CLIENT_JOIN` header (`<IBIB`)."""
    base = DEFAULT_SERVER_CHALLENGE if server_challenge is None else (int(server_challenge) & 0xFFFFFFFF)
    plat = int(platform) & 0xFF
    mask = 0xFE1 if plat == 1 else 0xFE0
    challenge = (base ^ mask) & 0xFFFFFFFF
    return struct.pack("<IBIB", challenge, plat, int(version) & 0xFFFFFFFF, int(fingerprint) & 0xFF)


def patch_join_bytes(raw, version, platform=1, server_challenge=None):
    """Return `client_join` payload with exact 10-byte `<IBIB` header and untouched nick."""
    data = bytes(raw)
    if len(data) < 10:
        return data
    header = build_join_header(version, platform=platform, server_challenge=server_challenge, fingerprint=data[9])
    return header + data[10:]


def _v_android(raw, version, server_challenge=None):
    return patch_join_bytes(raw, version, platform=1, server_challenge=server_challenge)


def _v_platform2(raw, version, server_challenge=None):
    return patch_join_bytes(raw, version, platform=2, server_challenge=server_challenge)


JOIN_VARIANTS = (
    ("Android CBT (platform=1)", _v_android),
    ("Platform 2", _v_platform2),
)


def build_variant(index, raw, version, server_challenge=None):
    _, builder = JOIN_VARIANTS[int(index) % len(JOIN_VARIANTS)]
    return builder(raw, version, server_challenge=server_challenge)


def variant_name(index):
    if index is None:
        return JOIN_VARIANTS[0][0]
    return JOIN_VARIANTS[int(index) % len(JOIN_VARIANTS)][0]


def _parse_tagged_int(text):
    raw = str(text or "").strip()
    if not raw.startswith(_PIN_PREFIX):
        raise ValueError("stale format")
    return int(raw[len(_PIN_PREFIX):])


def _next_variant():
    """Return `(index, pinned)` for this connect attempt; defaults to index 0 (`platform=1`)."""
    lock = None
    try:
        try:
            VARIANT_COUNTER.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            lock = open(str(VARIANT_COUNTER) + ".lock", "w")
            fcntl.flock(lock, fcntl.LOCK_EX)
        except OSError:
            lock = None
        try:
            pinned = _parse_tagged_int(VARIANT_PIN.read_text())
            return pinned % len(JOIN_VARIANTS), True
        except (OSError, ValueError):
            pass
        try:
            counter = _parse_tagged_int(VARIANT_COUNTER.read_text())
        except (OSError, ValueError):
            counter = 0
        index = counter % len(JOIN_VARIANTS)
        try:
            VARIANT_COUNTER.write_text(f"{_PIN_PREFIX}{counter + 1}")
        except OSError:
            pass
        return index, False
    finally:
        if lock is not None:
            try:
                fcntl.flock(lock, fcntl.LOCK_UN)
                lock.close()
            except OSError:
                pass


def _pin_index(index):
    if index is None:
        return
    try:
        VARIANT_PIN.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        VARIANT_PIN.write_text(f"{_PIN_PREFIX}{int(index)}")
    except OSError:
        pass


def _reject_index(index):
    try:
        VARIANT_PIN.unlink(missing_ok=True)
    except OSError:
        pass
    if index is None:
        return
    try:
        counter = _parse_tagged_int(VARIANT_COUNTER.read_text())
    except (OSError, ValueError):
        counter = int(index) + 1
    nxt = counter if counter > int(index) else int(index) + 1
    if nxt % len(JOIN_VARIANTS) == int(index) % len(JOIN_VARIANTS):
        nxt += 1
    try:
        VARIANT_COUNTER.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        VARIANT_COUNTER.write_text(f"{_PIN_PREFIX}{nxt}")
    except OSError:
        pass


def pin_current_variant():
    """Pin the variant that reached INIT_GAME."""
    _pin_index(_CURRENT_VARIANT.get("index"))


def reject_current_variant():
    """Unpin rejected variant and advance counter to try the alternate platform next."""
    index = _CURRENT_VARIANT.get("index")
    _CURRENT_VARIANT["index"] = None
    _reject_index(index)


def pin_session_variant(session):
    """Pin the variant stored on `session` without cross-bot races."""
    _pin_index(getattr(session, "_br_variant_index", None))


def reject_session_variant(session):
    """Reject and unpin the variant stored on `session`; return rejected index or None."""
    index = getattr(session, "_br_variant_index", None)
    if session is not None:
        session._br_variant_index = None
    if index is not None:
        _reject_index(index)
    return index


_CURRENT_VARIANT = {"index": None}


def fetch_version(timeout=6):
    """Fetch current CBT2 build number from brvercheck; cache-backed, never raises."""
    cached = _read_cache()
    if cached is not None and _cache_fresh():
        return cached
    try:
        request = urllib.request.Request(
            VERSION_URL, headers={"User-Agent": "Bbot-version-check"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = response.read(64).decode("ascii", "replace")
        match = re.search(r"\d+", text)
        if not match:
            raise ValueError("no number in version file")
        value = int(match.group())
        _write_cache(value)
        return value
    except Exception:
        return cached if cached is not None else FALLBACK


def _read_cache():
    try:
        value = int(CACHE.read_text().strip())
        # Discard stale pre-1630 cache files left over from older runs.
        return value if value >= FALLBACK else None
    except (OSError, ValueError):
        return None


def _write_cache(value):
    try:
        CACHE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        CACHE.write_text(str(int(value)))
    except OSError:
        pass


def _cache_fresh():
    try:
        return time.time() - CACHE.stat().st_mtime < CACHE_TTL
    except OSError:
        return False


def _encode_join_payload(nickname, version, variant_idx, server_challenge=None):
    nick_bytes = str(nickname or "").encode("ascii", errors="ignore")[:32]
    base_raw = (
        build_join_header(PROD_CLIENT_VERSION, platform=2, server_challenge=server_challenge)
        + bytes([len(nick_bytes)])
        + nick_bytes
    )
    return build_variant(variant_idx, base_raw, version, server_challenge=server_challenge)


def install(ip, port, note=None, force=False, variant_index=None):
    """Patch engine `client_join` when `ip:port` is a CBT2 / version-checked endpoint."""
    if not force and not is_version_endpoint(ip, port):
        return None
    manual = override_value()
    version = manual if manual is not None else fetch_version()
    source = "вручную" if manual is not None else "brvercheck cbt2"
    if variant_index is None:
        index, pinned = _next_variant()
    else:
        index, pinned = int(variant_index) % len(JOIN_VARIANTS), False
    _CURRENT_VARIANT["index"] = index
    try:
        import samp.packets as samp_packets
        rpc_builders = samp_packets.RPC_BUILDERS
        rpc_constants = samp_packets.RPCConstants

        def payload_client_join(nickname, server_challenge=None):
            shaped = _encode_join_payload(nickname, version, index, server_challenge=server_challenge)
            if note is not None:
                try:
                    note(f"join отправлен ({nickname}): {shaped.hex()}")
                except Exception:
                    pass
            return shaped, len(shaped) * 8

        if hasattr(samp_packets, "RPCBuilder"):
            samp_packets.RPCBuilder.payload_client_join = staticmethod(payload_client_join)
        rpc_builders["client_join"] = (rpc_constants.CLIENT_JOIN, payload_client_join)
    except Exception:
        return None
    if note is not None:
        note(f"Версия клиента для сервера: {version} ({source}) — "
             f"профиль {index + 1}/{len(JOIN_VARIANTS)} «{variant_name(index)}»"
             f"{' (закреплён)' if pinned else ''}")
    return version


def attach_session_join(session, ip, port, note=None, force=False, variant_index=None):
    """Bind per-session `send_rpc_client_join` so concurrent in-process bots stay isolated."""
    from core import logger as _engine_logger
    from samp.constants import RPC as RPCConstants
    from samp.packets import PacketBuilder, RPCBuilder

    use_cbt = bool(force or is_version_endpoint(ip, port))
    if not use_cbt:
        session._br_variant_index = None
        session._br_last_variant_index = None

        def _send_prod_join():
            _engine_logger.info(f"Sending RPC_CLIENT_JOIN ({session.nickname})")
            nick_bytes = str(session.nickname or "").encode("ascii", errors="ignore")[:32]
            raw = (
                build_join_header(
                    PROD_CLIENT_VERSION, platform=2, server_challenge=session._server_challenge
                )
                + bytes([len(nick_bytes)])
                + nick_bytes
            )
            pkt = PacketBuilder.rpc(RPCBuilder.create(RPCConstants.CLIENT_JOIN, raw, len(raw) * 8))
            session._sender.send(pkt, rpc_name="client_join")

        session.send_rpc_client_join = _send_prod_join
        return None

    manual = override_value()
    version = manual if manual is not None else fetch_version()
    source = "вручную" if manual is not None else "brvercheck cbt2"
    if variant_index is None:
        try:
            pinned_val = _parse_tagged_int(VARIANT_PIN.read_text())
            index, pinned = pinned_val % len(JOIN_VARIANTS), True
        except (OSError, ValueError):
            index, pinned = 0, False
    else:
        index, pinned = int(variant_index) % len(JOIN_VARIANTS), False
    session._br_variant_index = index
    session._br_last_variant_index = index

    def _send_cbt_join():
        _engine_logger.info(f"Sending RPC_CLIENT_JOIN ({session.nickname})")
        shaped = _encode_join_payload(
            session.nickname, version, index, server_challenge=session._server_challenge
        )
        if note is not None:
            try:
                note(f"join отправлен ({session.nickname}): {shaped.hex()}")
            except Exception:
                pass
        pkt = PacketBuilder.rpc(RPCBuilder.create(RPCConstants.CLIENT_JOIN, shaped, len(shaped) * 8))
        session._sender.send(pkt, rpc_name="client_join")

    session.send_rpc_client_join = _send_cbt_join
    if note is not None:
        note(f"Версия клиента для сервера: {version} ({source}) — "
             f"профиль {index + 1}/{len(JOIN_VARIANTS)} «{variant_name(index)}»"
             f"{' (закреплён)' if pinned else ''}")
    return version


def load_server_ips(engine_dir=None):
    """Load IP -> server-code mappings from `server_ips.txt` plus CBT2 overrides (cached)."""
    cache_key = str(engine_dir) if engine_dir is not None else ""
    with _SERVER_IPS_LOCK:
        cached = _SERVER_IPS_CACHE.get(cache_key)
        if cached is not None:
            return dict(cached)
    mapping = dict(_FALLBACK_SERVER_IPS)
    if engine_dir is not None:
        path = Path(engine_dir) / "server_ips.txt"
        if path.is_file():
            try:
                for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = raw_line.strip()
                    if not line or line.startswith("#") or ":" not in line:
                        continue
                    host_ip, name = line.split(":", 1)
                    host_ip, name = host_ip.strip(), name.strip().upper()
                    if host_ip and name:
                        mapping[host_ip] = name
            except OSError:
                pass
    mapping.update(CBT_SERVER_HOSTS)
    with _SERVER_IPS_LOCK:
        _SERVER_IPS_CACHE[cache_key] = dict(mapping)
    return mapping


def resolve_whitelist_targets(ip, port, server_names=None, host_suffix="blackrussia.online"):
    """Resolve HTTP Anti-DDoS `Host` header and target IPv4 list for `ip:port`."""
    target_ip = str(ip).strip()
    names = load_server_ips() if server_names is None else dict(server_names)
    canonical_by_name = {}
    for mapped_ip, mapped_name in names.items():
        if mapped_ip not in CBT_SERVER_HOSTS and mapped_name.upper() not in canonical_by_name:
            canonical_by_name[mapped_name.upper()] = mapped_ip

    server_code = names.get(target_ip)
    if server_code:
        http_host = f"{server_code.lower()}.{host_suffix}"
        canonical_ip = canonical_by_name.get(server_code.upper())
        targets = [target_ip]
        if canonical_ip and canonical_ip != target_ip:
            targets.append(canonical_ip)
        return http_host, targets

    if target_ip.startswith("80.66.") or target_ip.startswith("185.169.134."):
        http_host = f"red.{host_suffix}"
        canonical_ip = canonical_by_name.get("RED")
        targets = [target_ip]
        if canonical_ip and canonical_ip != target_ip:
            targets.append(canonical_ip)
        return http_host, targets

    if target_ip == "127.0.0.1" or int(port) != 5125:
        return f"red.{host_suffix}", [target_ip]
    return target_ip, [target_ip]


def derive_device_identity(seed):
    """Build deterministic per-account Android telemetry (`screenId=38`, `t=9`)."""
    material = str(seed or "bbot").encode("utf-8")

    def digest(tag):
        return hashlib.sha256(material + b":" + tag).digest()

    d_fid = digest(b"fid")
    fid_bytes = bytes([0x70 | (d_fid[0] & 0x0F)]) + d_fid[1:16]
    fid = base64.urlsafe_b64encode(fid_bytes).decode("ascii").rstrip("=")
    appmetrica_num = 10**18 + (int.from_bytes(digest(b"appmetrica")[:8], "big") % (8 * 10**18))
    ad_uuid = str(uuid.UUID(bytes=digest(b"ad_id")[:16], version=4))
    return {
        "t": 9,
        "id": fid,
        "firebase_app_instance_id": digest(b"firebase").hex()[:32],
        "appmetrica_device_id": str(appmetrica_num),
        "adjust_id": digest(b"adjust").hex()[:32],
        "android_id": digest(b"android_id").hex()[:16],
        "ad_id": ad_uuid,
    }


def derive_user_agent(seed):
    """Pick a deterministic Android Dalvik User-Agent per account."""
    digest = hashlib.sha256(str(seed or "bbot").encode("utf-8") + b":ua").digest()
    return _ANDROID_USER_AGENTS[int.from_bytes(digest[:4], "big") % len(_ANDROID_USER_AGENTS)]


class WhitelistHttpPrePing:
    """HTTP Anti-DDoS pre-ping with `*.blackrussia.online` Host, proxy safety, and cookie skip."""

    __slots__ = ("session", "http_host", "targets", "_user_agent", "port", "timeout",
                 "enabled", "_log_fn", "_lock", "_succeeded", "_attempts")

    def __init__(self, session, http_host, targets, user_agent, port=80, timeout=3.0,
                 enabled=True, log_fn=None):
        self.session = session
        self.http_host = str(http_host)
        self.targets = list(dict.fromkeys(str(t).strip() for t in targets if str(t).strip()))
        self._user_agent = str(user_agent)
        self.port = int(port)
        self.timeout = max(0.2, float(timeout))
        self.enabled = bool(enabled)
        self._log_fn = log_fn
        self._lock = threading.Lock()
        self._succeeded = False
        self._attempts = 0

    def reset_session(self):
        with self._lock:
            self._succeeded = False
            self._attempts = 0

    def user_agent(self):
        return self._user_agent

    def _log(self, msg):
        if self._log_fn is not None:
            try:
                self._log_fn(msg)
            except Exception:
                pass

    def _request_target(self, target_ip, request_bytes, timeout):
        proxy = getattr(self.session, "proxy", None)
        proxy_configured = bool(proxy is not None and proxy.is_configured())
        if getattr(self.session, "_proxy_required", False) and not proxy_configured:
            return False
        try:
            if proxy_configured:
                response = proxy.tcp_request(target_ip, self.port, request_bytes, timeout=timeout)
            else:
                with socket.create_connection((target_ip, self.port), timeout=timeout) as sock:
                    sock.settimeout(timeout)
                    sock.sendall(request_bytes)
                    response = sock.recv(256)
            if response:
                self._log(f"HTTP whitelist {target_ip} (Host: {self.http_host}): {bytes(response)[:80]!r}")
                return True
            return False
        except OSError:
            return False

    def ping(self, reason="before OPEN_CONNECTION_REQUEST"):
        if not self.enabled or not self.targets:
            return True
        with self._lock:
            if self._succeeded or reason == "before OPEN_CONNECTION_REQUEST":
                return True
            if self._attempts >= 2:
                return False
            self._attempts += 1

        proxy = getattr(self.session, "proxy", None)
        proxy_configured = bool(proxy is not None and proxy.is_configured())
        if getattr(self.session, "_proxy_required", False) and not proxy_configured:
            return False

        request_bytes = (
            "GET / HTTP/1.1\r\n"
            f"User-Agent: {self._user_agent}\r\n"
            f"Host: {self.http_host}\r\n"
            "Connection: Keep-Alive\r\n"
            "Accept-Encoding: gzip\r\n"
            "\r\n"
        ).encode("ascii", errors="ignore")

        if len(self.targets) == 1:
            ok = self._request_target(self.targets[0], request_bytes, self.timeout)
        else:
            results = [False] * len(self.targets)

            def run_one(idx, target_ip):
                results[idx] = self._request_target(target_ip, request_bytes, self.timeout)

            threads = [
                threading.Thread(target=run_one, args=(idx, target_ip), daemon=True)
                for idx, target_ip in enumerate(self.targets)
            ]
            for thread in threads:
                thread.start()
            deadline = time.monotonic() + self.timeout + 0.2
            for thread in threads:
                remaining = max(0.0, deadline - time.monotonic())
                thread.join(remaining)
            ok = any(results)

        if ok:
            with self._lock:
                self._succeeded = True
        return ok


def configure_session(session, ip, port, seed, engine_dir=None, emitter=None,
                      log_fn=None, note_fn=None, http_port_override=None):
    """Attach HTTP Anti-DDoS whitelist and `screenId=99` -> `t:9` telemetry to `SampSession`."""
    server_names = load_server_ips(engine_dir)
    http_host, targets = resolve_whitelist_targets(ip, port, server_names)
    http_port = 80
    if str(ip).strip() == "127.0.0.1":
        raw_port = str(http_port_override or os.environ.get("_BBOT_TEST_HTTP_PORT") or "")
        if raw_port.isdecimal():
            http_port = int(raw_port)

    session.http_pre_ping = WhitelistHttpPrePing(
        session,
        http_host=http_host,
        targets=targets,
        user_agent=derive_user_agent(seed),
        port=http_port,
        log_fn=log_fn,
    )

    if emitter is not None:
        identity = derive_device_identity(seed)
        state = {"sent": False}

        @emitter.on("onconnect", sync=True)
        def _reset_device_telemetry(_api):
            state["sent"] = False

        @emitter.on("onReceiveJSON", key=99, sync=True)
        def _on_device_telemetry_request(api, _interface_id, _data):
            if state["sent"]:
                return
            state["sent"] = True
            if api.session.send_json(38, identity, packet_name="interface_device_info"):
                if note_fn is not None:
                    try:
                        note_fn("Телеметрия устройства (t:9) отправлена по запросу сервера")
                    except Exception:
                        pass
