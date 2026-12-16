"""Entrance to 24/7. The quest HUD and the server position can change in either order."""
import math
import time
from game_interaction import CONTEXT_INTERACTION
from story_gps import point
from story_routes import routes

SHOP_STAGES = {"drive_shop": "drive_shop", "medkit_buy": "drive_shop",
               "enter_shop": "enter_shop", "repair_buy": "enter_shop"}
MEDKIT_COUNTER = (1547.13, 414.24, 1001.04)


def counter_pickup(api, pos):
    """Find the streamed goods counter, never the exit or a recorded session ID."""
    if math.dist(pos, MEDKIT_COUNTER) > 1.5:
        return None
    matches = []
    for key, row in api.getallpickups().items():
        if (type(key) is not int or key < 0 or not isinstance(row, dict)
                or row.get("model_id") != 1314 or row.get("spawn_type") != 23):
            continue
        xyz = point([row.get(axis) for axis in "xyz"])
        if xyz and math.dist(xyz, MEDKIT_COUNTER) <= 0.8 and math.dist(xyz, pos) <= 1.5:
            matches.append(key)
    return matches[0] if len(matches) == 1 else None


class ShopVisit:
    def __init__(self, entrance, *, position=None, goal=None):
        self.entrance = entrance
        self.door = tuple(routes()[entrance + ".walk"]["points"][-1])
        # The GPS first marks the parking place. Only the later marker at the
        # glass doors can refine the on-foot destination on this route.
        if entrance == "drive_shop" and goal and math.dist(goal, self.door) <= 1:
            self.door = (*goal[:2], self.door[2])
        elif (entrance == "drive_shop" and position and goal and math.dist(position, self.door) > 15
                and math.dist(position, goal) <= 15 and abs(position[2] - goal[2]) < 3):
            self.door = (*goal[:2], position[2])
        self.target = self.door
        self.pickup = None
        self.scan = "жду игровые точки у входа"
        self.arrived = None
        self.inside = False
        self.sent = set()
        self.error = None
        self.events = []

    def note(self, message):
        if not self.events or self.events[-1] != message:
            self.events = (self.events + [message])[-5:]

    def scan_door(self, api):
        # Door models and IDs may differ across sessions. Never pick a random
        # nearby item. The recorded floor height avoids walking below the map.
        matches = []
        try:
            for key, row in api.getallpickups().items():
                if type(key) is not int or key < 0 or not isinstance(row, dict):
                    continue
                xyz = point([row.get(axis) for axis in "xyz"])
                if (xyz and math.dist(self.door[:2], xyz[:2]) <= 2
                        and abs(self.door[2] - xyz[2]) <= 1.6):
                    matches.append((key, xyz))
        except Exception as exc:
            self.scan = "ошибка чтения пикапов " + type(exc).__name__
            self.pickup = None
            return
        self.pickup = None
        self.target = self.door
        if len(matches) == 1:
            self.pickup, xyz = matches[0]
            self.target = (*xyz[:2], self.door[2])
            self.scan = f"пикап ID {self.pickup}"
        elif matches:
            self.scan = f"у двери {len(matches)} пикапа, ID неоднозначен"
        else:
            self.scan = "пикап у двери не найден, использую точку из видео"

    def prepare(self, api, stage, pos):
        """Return a blocking status when no exterior movement is appropriate."""
        if pos is None:
            return "24/7 · жду координаты персонажа"
        if math.dist(pos, routes()["medkit_buy.walk"]["points"][0]) < 12:
            if not self.inside:
                self.inside = True
                self.note("Перенос в интерьер 24/7 подтверждён координатами")
            if stage == self.entrance:
                return "24/7 · внутри магазина, жду задание на покупку"
            return None
        if self.inside:
            return "24/7 · персонаж покинул зону прилавка, жду позицию в магазине"
        if api.getbotinterior() != 0:
            return "24/7 · интерьер изменился, жду координаты магазина"
        if math.dist(pos, self.door) < 15 and not self.sent:
            self.scan_door(api)
        return None

    def stand(self, api, send):
        pos = point(api.getbotposition())
        if not pos or api.getbotinterior() != 0 or api.getbottargetposition() is not None:
            return "24/7 · жду остановки на входе"
        if math.dist(pos, self.target) > 0.25:
            return "24/7 · персонаж ещё не на точке входа"
        now = time.monotonic()
        if self.arrived is None:
            self.arrived = now
            self.note("Остановка у двери · " + self.scan)
        elapsed = now - self.arrived
        if self.error:
            return self.error
        if self.pickup is not None and not self.sent:
            method, key = "pickup", self.pickup
        elif elapsed >= 2 and "interact" not in self.sent:
            # The video also shows the contextual door button. Allow the
            # server to transfer the player before trying it, at most once.
            method, key = "interact", CONTEXT_INTERACTION
        else:
            if elapsed >= 10:
                return f"24/7 · вход не подтверждён за {int(elapsed)} с · {self.scan}. Сервер не сменил позицию"
            return "24/7 · стою у входа, жду переноса в магазин · " + self.scan
        self.sent.add(method)
        label = f"Пикап ID {key}" if method == "pickup" else "Кнопка входа"
        try:
            if send(api, key, "Вход в 24/7", method) is False:
                raise ValueError("rejected")
        except Exception as exc:
            self.error = f"24/7 · {label} · ошибка отправки {type(exc).__name__}"
            self.note(self.error)
            return self.error
        self.note(label + " · запрос отправлен")
        return "24/7 · " + self.events[-1] + ", жду интерьер"

    def snapshot(self):
        return {"target": self.target, "scan": self.scan, "inside": self.inside,
                "events": self.events, "pickup": self.pickup}
