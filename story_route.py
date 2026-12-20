"""Movement and interactions for the Uncle Slava story."""
import math
import re
from tutorial import normalize
from story_paths import POINTS

FIRST_SHOP_ROUTE = POINTS["first_shop"]


def first_shop_task(task):
    return normalize(task) in ("отправиться в магазин 24/7",
                               "отправиться в магазин '24/7'",
                               "отправьтесь в магазин 24/7",
                               "отправьтесь в магазин '24/7'")


# The call is visible at about 01:24 of 39074.mp4, near (2237,-2096,21).
# Match the recorded turn rather than a fixed index in a particular sampling.
CALL_GATE_INDEX = min(range(len(FIRST_SHOP_ROUTE)),
                      key=lambda i: math.dist(FIRST_SHOP_ROUTE[i], (2237, -2096, 21)))
# Decoded and checksum-validated original capture: 135.751s, interface
# 114, {"c":1}, reliable (2), NOT reliable-ordered (3).
CALL_LINE_FINISHED = {"c": 1}


def finish_call_line(session):
    # Existing pinned sender profile supplies the observed reliability.
    return bool(session.send_json(114, dict(CALL_LINE_FINISHED),
                                  packet_name="interface_npc_dialog_response"))


def slava_call_type(data):
    if not isinstance(data, dict) or data.get("o") != 1:
        return None
    if normalize(data.get("h")) != "дядя слава" or normalize(data.get("b")) != "ответить":
        return None
    kind = data.get("t")
    return kind if type(kind) is int and 0 <= kind <= 255 else None


def valid_position(point):
    return isinstance(point, (tuple, list)) and len(point) == 3 and all(
        type(v) in (int, float) and math.isfinite(v) for v in point)


class FirstShopDrive:
    def __init__(self):
        self.reset()

    def reset(self):
        self.index = None
        self.pending = False
        self.failed = None
        self.call_type = None
        self.call_answered = False
        self.call_confirmed = False
        self.call_closed = False
        self.call_ack_reported = False
        self.call_line_end = None
        self.line_close_sent = False
        self.line_close_ack_reported = False
        self.call_quest_restored = False
        self.parking_target = None
        self.hud_hidden = False

    def observe_call(self, data):
        kind = slava_call_type(data)
        if kind is not None and not self.call_answered:
            self.call_type = kind
        elif isinstance(data, dict) and (data.get("c") == 1 or data.get("o") == 0):
            if self.call_answered:
                self.call_closed = True
            else:
                self.call_type = None

    def observe_quest(self, task):
        if first_shop_task(task):
            self.hud_hidden = False
            if self.call_answered:
                self.call_confirmed = True
                if self.line_close_sent and not self.call_quest_restored:
                    self.call_quest_restored = True
                    return True
        return False

    def observe_instruction(self, text, duration=None, now=None):
        """The recorded successful call permits driving while the NPC speaks."""
        if not self.call_answered or self.call_confirmed:
            return False
        text = normalize(text)
        if (text.startswith("дядя слава: алло!") and "аккуратней там за рулем" in text
                and "чтоб ни царапины" in text):
            self.call_confirmed = True
            if (type(duration) in (int, float) and math.isfinite(duration) and 0 < duration <= 60
                    and type(now) in (int, float) and math.isfinite(now)):
                self.call_line_end = now + duration
            return True
        if re.search(r'\b(?:не|нельзя|остановись|остановитесь|погоди|подожди)\b', text):
            return False
        if 'магазин' in text and re.search(r'\b(?:езжай|езжайте|поезжай|поезжайте|отправляйся|отправляйтесь|продолжай|продолжайте|ехать|отправиться)\b', text):
            self.call_confirmed = True
            return True
        return False

    def needs_line_close(self, now):
        return (self.call_line_end is not None and not self.line_close_sent
                and self.hud_hidden and now >= self.call_line_end)

    def observe_destination(self, point):
        """Require a newly issued live destination marker near the recorded shop."""
        if (self.call_answered and not self.call_confirmed and valid_position(point)
                and math.dist(point, FIRST_SHOP_ROUTE[-1]) <= 35):
            self.call_confirmed = True
            return True
        return False

    @property
    def waiting_call(self):
        return (not self.call_confirmed and
                (self.call_type is not None or self.call_answered or self.hud_hidden
                 or (self.index is not None and self.index > CALL_GATE_INDEX)))

    def next_point(self, position, moving):
        if self.failed or not valid_position(position):
            return None
        if self.index is None:
            if math.dist(position, FIRST_SHOP_ROUTE[0]) > 18:
                self.failed = "wrong_spawn"
                return None
            self.index = 0
        if moving:
            return None
        if self.pending:
            if math.dist(position, FIRST_SHOP_ROUTE[self.index]) > 3:
                self.failed = "waypoint_not_reached"
                return None
            self.pending = False
            self.index += 1
        while self.index < len(FIRST_SHOP_ROUTE) and math.dist(position, FIRST_SHOP_ROUTE[self.index]) <= 2:
            self.index += 1
            if self.waiting_call:
                break
        if self.waiting_call or self.done:
            return None
        self.pending = True
        return FIRST_SHOP_ROUTE[self.index]

    @property
    def done(self):
        return self.index == len(FIRST_SHOP_ROUTE)


FIRST_SHOP_FOOT_ROUTE = POINTS["first_door"]
FIRST_SHOP_ENTRANCE = FIRST_SHOP_FOOT_ROUTE[-1]


def first_shop_entry_task(task):
    return normalize(task) in ("войти в магазин 24/7", "войти в магазин '24/7'",
                               "войдите в магазин 24/7", "войдите в магазин '24/7'")


def first_shop_parking_marker(icons, position):
    """Use a unique live marker close to the observed parking position,
    excluding the recorded pedestrian entrance."""
    if not valid_position(position) or not isinstance(icons, dict):
        return None
    if math.dist(position, FIRST_SHOP_ROUTE[-1]) > 15:
        return None
    candidates = set()
    for marker in icons.values():
        if not isinstance(marker, dict) or marker.get("type") != 85 or marker.get("style") != 0:
            continue
        point = marker.get("position")
        if (valid_position(point) and math.dist(point, FIRST_SHOP_ROUTE[-1]) <= 12
                and math.dist(point, FIRST_SHOP_ENTRANCE) > 4
                and math.dist(position, point) <= 15
                and abs(position[2] - point[2]) <= 4):
            candidates.add(tuple(point))
    return next(iter(candidates)) if len(candidates) == 1 else None


def first_shop_entry_marker(icons, position):
    """Select a unique live GPS marker near the observed door, not a pickup."""
    if not valid_position(position) or not isinstance(icons, dict):
        return None
    if math.dist(position, FIRST_SHOP_ENTRANCE) > 25:
        return None
    candidates = set()
    for marker in icons.values():
        if not isinstance(marker, dict) or marker.get("type") != 85 or marker.get("style") != 0:
            continue
        point = marker.get("position")
        if (valid_position(point) and math.dist(point, FIRST_SHOP_ENTRANCE) <= 4
                and math.dist(position, point) <= 25
                and abs(position[2] - point[2]) <= 4):
            candidates.add(tuple(point))
    return next(iter(candidates)) if len(candidates) == 1 else None


class FirstShopEntry:
    """One exit request and one walking request per live entrance target."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.started = False
        self.exit_sent = False
        self.parked_at = None
        self.exit_at = None
        self.door_reported = False
        self.progress_payload = None
        self.progress_due = None
        self.progress_sent = False
        self.walk_point = None
        self.foot_index = 0
        self.foot_pending = False
        self.initial_interior = None
        self.failed = None

    def begin(self, position, interior):
        if self.started:
            return True
        if not valid_position(position) or math.dist(position, FIRST_SHOP_ROUTE[-1]) > 15:
            return False
        self.started = True
        self.initial_interior = interior
        return True

    def observe_progress(self, data, now):
        """Acknowledge only the live 'progress saved' notification at this stage."""
        if (not self.started or self.progress_payload is not None
                or not isinstance(data, dict) or data.get("o") != 1
                or data.get("t") != 3 or data.get("s") != -1
                or normalize(data.get("i")).replace("ё", "е") != "прогресс сохранен"
                or type(data.get("b")) is not int or not 0 <= data["b"] <= 2147483647):
            return False
        self.progress_payload = {"b": data["b"], "s": -1, "t": 1}
        # Original capture: 142.807s notification, 144.710s response.
        self.progress_due = now + 1.9
        return True

    def progress_reply(self, now):
        if (self.progress_payload is not None and not self.progress_sent
                and self.progress_due is not None and now >= self.progress_due):
            return dict(self.progress_payload)
        return None

    def parking_ready(self, now, moving):
        """The reference player stops for about two seconds before exiting."""
        if moving:
            self.parked_at = None
            return False
        if self.parked_at is None:
            self.parked_at = now
        return now - self.parked_at >= 2.0

    def foot_ready(self, now):
        return self.exit_at is None or now - self.exit_at >= 1.0

    def fallback_point(self, position):
        """Short recorded outdoor path; no interaction or interior teleport."""
        if (not self.started or self.failed or not valid_position(position)
                or math.dist(position, FIRST_SHOP_ENTRANCE) > 15):
            return None
        if self.foot_pending:
            if math.dist(position, FIRST_SHOP_FOOT_ROUTE[self.foot_index]) > 1.5:
                self.failed = "foot_waypoint_not_reached"
                return None
            self.foot_index += 1
            self.foot_pending = False
        while self.foot_index < len(FIRST_SHOP_FOOT_ROUTE):
            point = FIRST_SHOP_FOOT_ROUTE[self.foot_index]
            if math.dist(position, point) > 0.6:
                self.foot_pending = True
                return point
            self.foot_index += 1
        return None

    def entered(self, interior):
        return (self.started and self.initial_interior is not None
                and interior is not None and interior != self.initial_interior)


class QuestDrive:
    """Follow fresh short server checkpoints after the first shop, never a distant GPS pin."""

    TASKS = {"ехать на заправку", "отъехать от заправки", "отправиться в арзамас", "отправиться к шахте",
             "вернуться к дяде славе"}

    def __init__(self):
        self.reset()

    def reset(self):
        self.active = False
        self.points = {}
        self.sent = set()
        self.failed = False

    def quest(self, task):
        self.reset()
        self.active = normalize(task) in self.TASKS or first_shop_task(task)

    def observe(self, source, point):
        if self.active:
            self.points[source] = tuple(point) if valid_position(point) else None

    def tick(self, api, frozen, busy):
        if self.failed:
            return "route_failed"
        if not self.active or busy or frozen is not False or api.getbotinterior() != 0:
            return "route_wait_control"
        if api.getbotsyncstate() != "vehicle":
            return "route_wait_driver"
        if api.getbottargetposition() is not None:
            return "route_moving"
        targets = {p for p in self.points.values() if p is not None}
        if len(targets) != 1:
            return "route_wait_checkpoint"
        target = targets.pop()
        if target in self.sent:
            return "route_wait_next"
        pos = api.getbotposition()
        if not valid_position(pos) or math.dist(pos, target) > 40 or abs(pos[2] - target[2]) > 4:
            return "route_wait_nearby"
        self.sent.add(target)
        if math.dist(pos, target) <= 1.5:
            return "route_wait_next"
        api.MoveToCoord(*target, mode="vehicle", completion_distance=1.5, stop_on_dialog=True)
        return "route_dispatched"


class LaterWalk:
    """Short pedestrian legs of the second shop and mine."""

    TASKS = {
        "выйти из магазина", "выйти из магазина 24/7", "выйти из магазина '24/7'",
        "купить ремонтный набор", "войти в шахту", "переодеться в рабочую форму",
        "сдать руду на пункт", "сдайте руду на пункт", "сдайте руду на ленту",
        "уволиться с работы и сдать форму", "выйти из шахты",
    }

    def __init__(self):
        self.quest(None)

    def quest(self, task):
        self.task = normalize(task)
        self.entry = first_shop_entry_task(task) or self.task in (
            "войти в шахту", "купить канистру с бензином")
        self.active = self.entry or self.task in self.TASKS
        self.target = None
        self.sent = set()
        self.exit_sent = False
        self.stopped_at = None
        self.failed = False

    def observe(self, point):
        if self.active:
            self.target = tuple(point) if valid_position(point) else None

    def tick(self, api, frozen, now):
        if self.failed:
            return "foot_failed"
        if not self.active or frozen is not False or api.getbottargetposition() is not None:
            self.stopped_at = None
            return "foot_wait_control"
        target = self.target
        pos = api.getbotposition()
        if target is None or not valid_position(pos):
            return "foot_wait_checkpoint"
        distance = math.dist(pos, target)
        if distance > 40 or abs(pos[2] - target[2]) > 4:
            return "foot_wait_nearby"
        sync = api.getbotsyncstate()
        if sync == "vehicle" and self.entry and api.getbotinterior() == 0:
            if self.exit_sent:
                return "foot_wait_exit"
            if self.stopped_at is None or math.dist(pos, self.stopped_at[1]) > 0.5:
                self.stopped_at = now, tuple(pos)
            if now - self.stopped_at[0] < 1:
                return "foot_wait_park"
            self.exit_sent = True
            if not api.setbotvehicle(0):
                self.failed = True
                return "foot_failed"
            return "foot_wait_exit"
        if sync != "onfoot":
            return "foot_wait_control"
        if self.entry and api.getbotinterior() != 0:
            return "foot_wait_next"
        if target in self.sent or distance <= 1:
            return "foot_wait_next"
        self.sent.add(target)
        api.MoveToCoord(*target, mode="walk", completion_distance=0.5, stop_on_dialog=True)
        return "foot_dispatched"
