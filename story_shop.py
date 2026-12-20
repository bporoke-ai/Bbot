"""Entrance to 24/7. The quest HUD and the server position can change in either order."""
import math
import time

from game_interaction import sync_standing
from story_gps import point
from story_routes import DOOR_TOLERANCE, routes

SHOP_STAGES = {"drive_shop": "drive_shop", "medkit_buy": "drive_shop",
               "enter_shop": "enter_shop", "repair_buy": "enter_shop"}
MEDKIT_COUNTER = (1547.13, 414.24, 1001.04)
SHOP_EXIT = (1544.05, 416.30, 1001.04)
SHOP_EXITS = {"exit_shop", "exit_second_shop"}
ENTRY_WAIT = 10


def parking_marker(goal):
    # Both the parking stop and the door can be offset from the recording.
    return (goal is not None and math.dist(goal, routes()["drive_shop.vehicle"]["points"][-1]) <= 12
            and math.dist(goal, routes()["drive_shop.walk"]["points"][-1]) > 4)


def shop_marker(feed):
    """Prefer the current 24/7 icon over a checkpoint left from driving."""
    door = routes()["drive_shop.walk"]["points"][-1]
    pins = {p for p in feed.icons.values() if math.dist(p, door) <= 4}
    if len(pins) == 1:
        return pins.pop()
    parking = {p for p in feed.icons.values() if parking_marker(p)}
    if len(parking) == 1 and not pins:
        return parking.pop()
    goal = feed.snapshot()["goal"]
    # Only an active icon can keep the driver waiting at the recorded stop.
    return None if parking_marker(goal) else goal


def shop_pickup(api, pos, *, leaving=False):
    """Identify only the current task's streamed pickup, never a captured ID."""
    anchor, model = (SHOP_EXIT, 19132) if leaving else (MEDKIT_COUNTER, 1314)
    if not point(pos) or math.dist(pos, anchor) > 1.5:
        return None
    pickups = api.getallpickups()
    if not isinstance(pickups, dict):
        return None
    matches = []
    for key, row in pickups.items():
        if (type(key) is not int or key < 0 or not isinstance(row, dict)
                or row.get("pickup_id", key) != key
                or row.get("model_id") != model or row.get("spawn_type") != 23):
            continue
        xyz = point([row.get(axis) for axis in "xyz"])
        if xyz and math.dist(xyz, anchor) <= 0.8 and math.dist(xyz, pos) <= 1.5:
            matches.append(key)
    return matches[0] if len(matches) == 1 else None


def counter_pickup(api, pos):
    return shop_pickup(api, pos)


class ShopVisit:
    def __init__(self, entrance, *, position=None, goal=None):
        self.entrance = entrance
        self.door = tuple(routes()[entrance + ".walk"]["points"][-1])
        self.arrived = None
        self.inside = False
        self.pin_visible = False
        self.progress_saved = False
        self.retried = False
        self.stepping_back = False
        self.events = []
        self._update_door(position, goal)

    def _update_door(self, position, goal):
        # GPS can replace the parking marker with the door after the car stops.
        if self.entrance != "drive_shop":
            return
        recorded = routes()["drive_shop.walk"]["points"][-1]
        visible = goal is not None and math.dist(goal, recorded) <= 4
        if self.pin_visible != visible:
            self.note("Получена метка двери 24/7" if visible else "Метка двери снята, жду переноса")
        if visible:
            if self.arrived is not None and (not self.pin_visible or
                                             (position and math.dist(position, goal) > DOOR_TOLERANCE)):
                self.arrived = None
                self.note("Метка двери уточнена после остановки")
            self.door = tuple(goal)
        elif (goal and self.arrived is None and position and math.dist(position, recorded) > 15
              and math.dist(position, goal) <= 15 and abs(position[2] - goal[2]) < 3):
            self.door = (*goal[:2], position[2])
        self.pin_visible = visible

    def note(self, message):
        if not self.events or self.events[-1] != message:
            self.events = (self.events + [message])[-5:]

    def prepare(self, api, stage, pos, *, goal=None, route=None):
        """Return a blocking status when no exterior movement is appropriate."""
        if pos is None:
            return "24/7 · жду координаты персонажа"
        entry = routes()["medkit_buy.walk"]["points"][0]
        if math.dist(pos, entry) < 12:
            if api.getbotinterior() == 0:
                return "24/7 · координаты магазина получены, жду смены интерьера"
            if not self.inside:
                if not sync_standing(api, entry, 12, inside=True):
                    return "24/7 · жду синхронизации в интерьере"
                self.inside = True
                self.note("Вход в 24/7 подтверждён, координаты в интерьере отправлены")
            if stage == self.entrance:
                return "24/7 · внутри магазина, жду задание на покупку"
            return None
        if self.inside:
            return "24/7 · персонаж покинул зону прилавка, жду позицию в магазине"
        if api.getbotinterior() != 0:
            return "24/7 · интерьер изменился, жду координаты магазина"
        self._update_door(pos, goal)
        # In the capture the pin disappears 2.003 s before the interior arrives.
        # Stop a retreat if the game accepted the door, but let the final
        # inward step reach the marker even on the second approach.
        can_retry = self.pin_visible and not self.progress_saved and stage == self.entrance
        if self.stepping_back and math.dist(pos, self.door) >= 2.5:
            self.stepping_back = False
        if self.stepping_back and not can_retry:
            return "24/7 · повторный подход остановлен, жду переноса в магазин"
        if (can_retry and not self.retried and self.arrived is not None
                and time.monotonic() - self.arrived >= ENTRY_WAIT
                and math.dist(pos, self.door) <= DOOR_TOLERANCE
                and api.getbottargetposition() is None and route is not None
                and route.repeat_door_approach(pos)):
            self.retried = True
            self.stepping_back = True
            self.arrived = None
            self.note("Метка остаётся у двери, повторяю подход один раз")
        return None

    def stand(self, api):
        """The server moves the player into the store on proximity alone."""
        pos = point(api.getbotposition())
        if not pos or api.getbotinterior() != 0 or api.getbottargetposition() is not None:
            return "24/7 · жду остановки на входе"
        if math.dist(pos, self.door) > DOOR_TOLERANCE:
            return "24/7 · персонаж ещё не на точке входа"
        now = time.monotonic()
        if self.arrived is None:
            if not sync_standing(api, self.door, DOOR_TOLERANCE, inside=False):
                return "24/7 · жду синхронизации у входа"
            self.arrived = now
            self.note("Персонаж у метки входа в 24/7, координаты отправлены")
        elapsed = now - self.arrived
        if elapsed >= ENTRY_WAIT:
            reason = ("прогресс сохранён" if self.progress_saved else
                      "метка входа отсутствует" if not self.pin_visible else "метка входа активна")
            return f"24/7 · вход не подтверждён за {int(elapsed)} с · {reason} · жду переноса в магазин"
        return "24/7 · стою у метки, жду переноса в магазин"

    def snapshot(self):
        return {"target": self.door, "inside": self.inside, "events": self.events}
