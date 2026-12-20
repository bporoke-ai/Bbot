"""Tutorial navigation and the optional on-screen ride skip."""
import json
import math
from pathlib import Path

from tutorial import normalize
from story_live import slava_car_task, return_car_task


with Path(__file__).with_suffix(".json").open(encoding="utf-8") as source:
    TRACKS = json.load(source)
POINTS = {key: tuple(map(tuple, track["points"])) for key, track in TRACKS.items()}

# The shop drive, first entrance, first shop interactions and styling have
# dedicated controllers. Repeated tasks are disambiguated by position and mode.
TASKS = {
    "подойти к дяде славе": ("intro",),
    "вернуться к дяде славе": ("back", "home_road", "home_park", "farewell"),
    "подойти к парковке автомобилей": ("parking",),
    "ехать на заправку": ("fuel",),
    "отъехать от заправки": ("pull_out",),
    "купить канистру с бензином": ("canister",),
    "войти в магазин 24/7": ("second_door",),
    "купить ремонтный набор": ("repair",),
    "выйти из магазина 24/7": ("second_exit",),
    "выйти из магазина": ("second_exit",),
    "отправиться в арзамас": ("arzamas",),
    "отправиться к шахте": ("mine_road", "mine_park"),
    "войти в шахту": ("mine_door",),
    "переодеться в рабочую форму": ("locker",),
    "сдайте руду на ленту": ("belt",),
    "сдать руду на пункт": ("belt",),
    "сдайте руду на пункт": ("belt",),
    "уволиться с работы и сдать форму": ("foreman",),
    "выйти из шахты": ("mine_exit",),
}
INDOORS = {"repair", "second_exit", "locker", "ore", "belt", "foreman", "mine_exit"}
GAPS = {"mine_road": "mine_park", "home_road": "home_park"}
# A request to leave a car is allowed only at these recorded parking spots.
PARKING = {"купить канистру с бензином": "pull_out", "войти в шахту": "mine_park",
           "вернуться к дяде славе": "home_park"}


def candidates(task):
    if slava_car_task(task):
        return ("first_car",)
    if return_car_task(task):
        return ("first_return", "second_return", "mine_return")
    return TASKS.get(task, ())


def join_point(pos, path):
    """Project onto a nearby leg, never cut across bends to the destination."""
    best = (math.inf, 0)
    for i, (a, b) in enumerate(zip(path, path[1:]), 1):
        v = tuple(y - x for x, y in zip(a, b))
        length2 = sum(x*x for x in v)
        ratio = sum((p - x)*d for p, x, d in zip(pos, a, v)) / (length2 or 1)
        projection = tuple(x + min(1, max(0, ratio))*d for x, d in zip(a, v))
        best = min(best, (math.dist(pos, projection), i if ratio >= 0 else i-1))
    return best


class PathFollower:
    def __init__(self):
        self.task = None
        self.answered_dialog = None
        self.quest("")

    def quest(self, text):
        task = normalize(text).replace("'24/7'", "24/7")
        if task == self.task:
            return
        self.task = task
        self.options = candidates(task)
        self.key = None
        self.index = 0
        self.pending = False
        self.failed = False
        self.stopped = None
        self.exit_sent = False
        self.job_requested = False
        self.offer = None
        self.requested_at = None

    def hide(self):
        self.offer = None
        if self.requested_at is not None:
            return  # The panel may disappear during the transition.
        if self.task == "переодеться в рабочую форму" and self.job_requested:
            self.quest("")
            self.options = ("ore",)
        elif self.task and not return_car_task(self.task):
            self.quest("")

    def notification(self, data, now):
        """Only use a current, explicitly labelled button from the ordinary UI."""
        self.offer = None
        if (self.requested_at is not None or GAPS.keys().isdisjoint(self.options)
                or not isinstance(data, dict) or set(data) != {"o","t","i","d","s","k","b"}
                or normalize(data["i"]) != "хочешь пропустить поездку?"
                or normalize(data["k"]) != "да"
                or not all(type(data[k]) is int for k in ("o","t","s","b","d"))
                or data["o"] != 1 or not 1 <= data["d"] <= 60 or not 0 <= data["t"] <= 255
                or not 0 <= data["s"] <= 2147483647 or not 0 <= data["b"] <= 255):
            return
        self.offer = (now + min(10, data["d"]), data["t"], data["s"], data["b"])

    def _skip(self, api, pos, now):
        if self.offer is None or self.key not in GAPS:
            return None
        expires, kind, notification, button = self.offer
        self.offer = None
        points = POINTS[self.key]
        if (now >= expires or math.dist(pos, points[-1]) > 75
                or join_point(pos, points)[0] > 8 or not api.is_connected()):
            return None
        if api.getbottargetposition() is not None:
            if not self.pending:
                return None
            api.StopMoveToCoord(reason="tutorial_ride_skip")
            if api.getbottargetposition() is not None:
                return None
        self.pending = False
        self.requested_at = now
        api.send_notification_response(notification_type=kind, notification_s=notification, button=button)
        return "route_skip_requested"

    def _select(self, pos, vehicle, interior):
        allowed = []
        for key in self.options:
            if (TRACKS[key]["mode"] == "vehicle") != vehicle or (key in INDOORS) != (interior != 0):
                continue
            distance, index = join_point(pos, POINTS[key])
            if distance <= (8 if vehicle else 2.5):
                allowed.append((distance, key, index))
        if not allowed:
            return False
        _, self.key, self.index = min(allowed)
        return True

    def _park(self, api, pos, now):
        if self.exit_sent:
            return "route_wait_exit"
        if self.stopped is None or math.dist(pos, self.stopped[1]) > 0.5:
            self.stopped = (now, tuple(pos))
        if now - self.stopped[0] < 1:
            return "route_wait_park"
        self.exit_sent = True
        if not api.setbotvehicle(0):
            self.failed = True
            return "route_failed"
        return "route_wait_exit"

    def tick(self, api, frozen, busy, now):
        """Return None to hand control back to ordinary markers and interactions."""
        if self.failed:
            return "route_failed"
        if self.requested_at is not None and now - self.requested_at >= 15:
            return "route_transfer_timeout"
        if not self.options or busy or frozen is not False:
            self.stopped = None
            return "route_wait_transfer" if self.requested_at is not None else None
        sync = api.getbotsyncstate()
        interior = api.getbotinterior()
        if sync not in ("vehicle", "onfoot") or type(interior) is not int or interior < 0:
            return None
        vehicle = sync == "vehicle"
        pos = api.getbotposition()
        if (not isinstance(pos, (tuple, list)) or len(pos) != 3 or
                not all(type(x) in (float, int) and math.isfinite(x) for x in pos)):
            return None
        parking = PARKING.get(self.task)
        if self.requested_at is not None:
            next_key = GAPS[self.key]
            if not vehicle or interior != 0 or math.dist(pos, POINTS[next_key][0]) > 8:
                return "route_wait_transfer"
            self.requested_at = None
            self.key, self.index = next_key, 0
        if self.offer is not None and vehicle and interior == 0:
            if self.key is None:
                self._select(pos, vehicle, interior)
            result = self._skip(api, pos, now)
            if result:
                return result
        if api.getbottargetposition() is not None:
            self.stopped = None
            return "route_moving" if self.pending else None
        if vehicle and interior == 0 and parking and math.dist(pos, POINTS[parking][-1]) <= 4:
            return self._park(api, pos, now)
        if self.key == "home_park" and not vehicle:
            self.key, self.pending = None, False
            self.options = ("farewell",)
        if self.key in GAPS:
            # There is no road recorded across the gap. Rejoin only after
            # independent position and driver sync on the far side.
            next_key = GAPS[self.key]
            if vehicle and interior == 0 and math.dist(pos, POINTS[next_key][0]) <= 8:
                self.key, self.index, self.pending = next_key, 0, False
            elif self.index == len(POINTS[self.key]) or not vehicle:
                return "route_wait_transfer"
        if self.key is None and not self._select(pos, vehicle, interior):
            return None
        key = self.key
        if (TRACKS[key]["mode"] == "vehicle") != vehicle or (key in INDOORS) != (interior != 0):
            return None
        points = POINTS[key]
        tolerance = 1.8 if vehicle else 0.65
        if self.pending:
            if math.dist(pos, points[self.index]) > tolerance:
                self.failed = True
                return "route_failed"
            self.pending = False
            self.index += 1
        while self.index < len(points) and math.dist(pos, points[self.index]) <= tolerance:
            self.index += 1
        if self.index == len(points):
            return "route_wait_transfer" if key in GAPS else None
        point = points[self.index]
        if math.dist(pos, point) > (36 if vehicle else 8) or abs(pos[2] - point[2]) > 4:
            return "route_wait_nearby"
        self.pending = True
        api.MoveToCoord(*point, mode=TRACKS[key]["mode"], completion_distance=1.2 if vehicle else 0.4,
                        stop_on_dialog=True)
        return "route_dispatched"
