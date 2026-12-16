"""Entrance to 24/7. The quest HUD and the server position can change in either order."""
import math
import time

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
        self.arrived = None
        self.inside = False
        self.events = []
        self._update_door(position, goal)

    def _update_door(self, position, goal):
        # GPS can replace the parking marker with the door after the car stops.
        if self.entrance != "drive_shop" or not goal or self.arrived is not None:
            return
        recorded = routes()["drive_shop.walk"]["points"][-1]
        if math.dist(goal, recorded) <= 1:
            self.door = (*goal[:2], recorded[2])
        elif (position and math.dist(position, recorded) > 15
              and math.dist(position, goal) <= 15 and abs(position[2] - goal[2]) < 3):
            self.door = (*goal[:2], position[2])

    def note(self, message):
        if not self.events or self.events[-1] != message:
            self.events = (self.events + [message])[-5:]

    def prepare(self, api, stage, pos, *, goal=None):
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
        self._update_door(pos, goal)
        return None

    def stand(self, api):
        """The server moves the player into the store on proximity alone."""
        pos = point(api.getbotposition())
        if not pos or api.getbotinterior() != 0 or api.getbottargetposition() is not None:
            return "24/7 · жду остановки на входе"
        if math.dist(pos, self.door) > 0.25:
            return "24/7 · персонаж ещё не на точке входа"
        now = time.monotonic()
        if self.arrived is None:
            self.arrived = now
            self.note("Персонаж у метки входа в 24/7")
        elapsed = now - self.arrived
        if elapsed >= 10:
            return f"24/7 · вход не подтверждён за {int(elapsed)} с · жду переноса в магазин"
        return "24/7 · стою у метки, жду переноса в магазин"

    def snapshot(self):
        return {"target": self.door, "inside": self.inside, "events": self.events}
