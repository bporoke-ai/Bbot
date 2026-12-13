"""Explicit test-server mining UI protocol. No inferred production wire IDs."""
from threading import RLock
import time

from story_mine import finite

PROTOCOL = "bbot.mine.v1"
NOT_SENT = "mine_not_sent"

def valid_round(value):
    return ((type(value) is int and 0 <= value < 2**53) or
            (type(value) is str and 0 < len(value) <= 64))

class MineAdapter:
    """One instance per worker; no cross-account shared state."""
    def __init__(self, config=None, clock=time.monotonic):
        config = config if isinstance(config, dict) else {}
        self.interface_id = config.get("interface_id")
        self.server = config.get("server")
        self.enabled = (config.get("enabled") is True
                        and isinstance(self.server, str) and bool(self.server.strip())
                        and type(self.interface_id) is int
                        and 0 <= self.interface_id <= 65535
                        and self.interface_id not in {3, 10, 13, 22, 33, 38, 39, 50, 63, 65, 73, 74, 76, 114})
        self.clock = clock
        self.lock = RLock()
        self.active = False
        self.disabled = False
        self.seq = -1
        self.state = None
        self.sent = set()

    def matches(self, api):
        if not self.enabled or self.disabled:
            return False
        try:
            return api.getserveraddress() == self.server and api.is_connected()
        except (AttributeError, RuntimeError, OSError):
            return False

    def enter(self, active):
        with self.lock:
            self.active = bool(active and not self.disabled)
            if not self.active:
                self.state = None

    def disconnect(self):
        with self.lock:
            self.disabled = True
            self.active = False
            self.state = None

    def receive(self, api, interface_id, data):
        if not self.matches(api) or type(interface_id) is not int or interface_id != self.interface_id:
            return False
        if not isinstance(data, dict) or data.get("protocol") != PROTOCOL:
            return False
        with self.lock:
            if not self.active or self.disabled:
                return False
            seq = data.get("seq")
            if type(seq) is not int or not self.seq < seq < 2**53:
                return False
            # Every fresh event replaces the previous snapshot, even if malformed.
            self.seq = seq
            self.state = None
            phase = data.get("phase")
            if phase == "closed":
                return True
            state = {"phase": phase, "sampled_at": self.clock()}
            if phase == "timing":
                rid = data.get("round_id")
                x, lo, hi = (data.get(k) for k in ("pointer", "green_start", "green_end"))
                if (data.get("open") is not True or not valid_round(rid)
                        or not all(finite(v) for v in (x, lo, hi))
                        or not 0 <= x <= 1 or not 0 <= lo < hi <= 1):
                    return False
                state.update(open=True, round_id=rid, pointer=x, green_start=lo, green_end=hi)
            elif phase == "digging":
                p = data.get("progress")
                if not finite(p) or not 0 <= p <= 100:
                    return False
                state["progress"] = p
            elif phase not in ("success", "failed"):
                return False
            self.state = state
            return True

    def snapshot(self, api):
        with self.lock:
            if not self.active or not self.matches(api) or self.state is None:
                return None
            if self.state["phase"] == "timing" and not 0 <= self.clock()-self.state["sampled_at"] <= .12:
                return None
            return dict(self.state)

    def press(self, api, round_id):
        with self.lock:
            state = self.snapshot(api)
            if (not state or state["phase"] != "timing" or not valid_round(round_id)
                    or state["round_id"] != round_id or round_id in self.sent):
                return NOT_SENT
            x, lo, hi = (state[k] for k in ("pointer", "green_start", "green_end"))
            margin = min((hi-lo)*.15, .025)
            if not lo + margin <= x <= hi - margin:
                return NOT_SENT
            send = getattr(api, "send_json", None)
            if not callable(send):
                return NOT_SENT
            # Mark before handing off: a transport exception can mean the packet
            # was already queued. Never repeat an uncertain request.
            self.sent.add(round_id)
            return send(self.interface_id, {"protocol": PROTOCOL,
                         "action": "press", "round_id": round_id, "seq": self.seq})

    def bind(self, api):
        return MineAPI(api, self)


class MineAPI:
    """Delegates all normal engine methods to the original API."""
    def __init__(self, api, adapter):
        self.api = api
        self.adapter = adapter

    def __getattr__(self, name):
        return getattr(self.api, name)

    def get_story_mine_state(self):
        return self.adapter.snapshot(self.api)

    def press_story_mine_timing(self, round_id):
        return self.adapter.press(self.api, round_id)
