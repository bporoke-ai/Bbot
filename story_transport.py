"""Parking and the assigned tutorial car. Never choose the nearest arbitrary vehicle."""
import math
import time

from story_gps import point
from story_kiosk import START
from story_shop import parking_marker

ENTER_CAR = {"enter_first", "enter_style_car", "enter_second_car", "enter_return_car"}
ENGINE_STAGES = {"enter_first", "start_engine", "drive_shop"}
# From the driver prompt to the single /e in 1000164314 (81.548 to 86.082 in the capture).
ENGINE_PROMPT_DELAY = 4.53
# The door replaces the parking pin at 153.690, the driver exits at 154.318.
SHOP_STOP_DELAY = 0.63
# Standing position at the parking prompt, part 1, 00:36.
PARKING = (2747.90, -2424.08, 21.83)


def position_of(vehicle):
    if not isinstance(vehicle, dict) or vehicle.get("interior", 0) != 0:
        return None
    return point([vehicle.get(axis) for axis in ("x", "y", "z")])


def nearby_pins(pos, checkpoint, icons):
    pin = point(checkpoint[:3]) if isinstance(checkpoint, (list, tuple)) else None
    pins = {point(m.get("position")) for m in icons.values()
            if isinstance(m, dict) and m.get("type") == 85 and m.get("style") == 0}
    return {p for p in pins | {pin} if p and math.dist(pos, p) <= 40 and abs(pos[2] - p[2]) <= 4}


class StoryTransport:
    def __init__(self):
        self.before_call = None
        self.car = None
        self.driver_confirmed_at = None
        self.engine_prompt_seen = False
        self.engine_sent_at = None
        self.engine_status = None
        self.engine_error = None
        self.shop_stop_at = None

    def first_engine(self, api, stage):
        """Gate both GPS and recorded driving. /e toggles, so never retry blindly."""
        if stage not in ENGINE_STAGES:
            self.driver_confirmed_at = None
            return None
        if api.getbotsyncstate() not in ("vehicle", "driver", "invehicle"):
            self.driver_confirmed_at = None
            if self.engine_sent_at is None and (self.car or stage != "enter_first"):
                return "Двигатель · жду посадки за руль машины Дяди Славы"
            return None
        seat = api.getbotvehicle()
        if not self.car or not isinstance(seat, dict) or seat.get("vehicle_id") != self.car[0]:
            self.driver_confirmed_at = None
            return "Двигатель · ID машины не совпадает с сюжетной"
        if seat.get("seat_id") != 0:
            self.driver_confirmed_at = None
            return "Двигатель · персонаж не на месте водителя"
        if self.engine_error:
            return self.engine_error
        if self.engine_sent_at is None:
            if not api.session.connected:
                self.driver_confirmed_at = None
                return "Двигатель · нет соединения с игрой"
            now = time.monotonic()
            if self.driver_confirmed_at is None or (stage == "start_engine" and not self.engine_prompt_seen):
                self.driver_confirmed_at = now
            if stage == "start_engine":
                self.engine_prompt_seen = True
            delay = ENGINE_PROMPT_DELAY if stage == "start_engine" else 2.0
            if now - self.driver_confirmed_at < delay:
                return f"Двигатель · за рулём, жду {delay:g} с перед /e"
            self.engine_sent_at = now
            try:
                if api.sendchat("/e") is False:
                    raise ValueError("rejected")
            except Exception as exc:
                self.engine_error = "Двигатель · ошибка отправки /e · " + type(exc).__name__
                return self.engine_error
            self.engine_status = f"Машина ID {self.car[0]} · за рулём, команда /e отправлена"
            return self.engine_status
        if stage == "start_engine":
            return "Двигатель · /e отправлена, жду задание ехать в 24/7"
        if time.monotonic() - self.engine_sent_at < 1:
            return "Двигатель · /e отправлена, жду перед выездом"
        return None

    def parking(self, actions, api, stand, checkpoint, icons, interact):
        if "dialog" in actions.sent or "parking_button" in actions.sent:
            return
        pos = point(api.getbotposition())
        if not pos or api.getbotinterior() != 0 or api.getbottargetposition() is not None:
            return
        pins = nearby_pins(pos, checkpoint, icons)
        if point(stand):
            pins = {p for p in pins if math.dist(p[:2], stand[:2]) > 3}
        recorded = point(stand) and math.dist(stand, START) <= 3
        if recorded and math.dist(pos, PARKING) <= 25:
            target = PARKING
        elif len(pins) == 1:
            target = pins.pop()
        else:
            actions.status = "Парковка · жду метку задания"
            return
        if math.dist(pos, target) > 1.1:
            return actions._once("parking_walk", lambda: api.MoveToCoord(
                *target, mode="walk", completion_distance=0.3, randomization=0, stop_on_dialog=True),
                "Подход к парковке")
        return actions._once("parking_button", interact, "Парковка · вызов транспорта")

    def remember(self, api):
        if self.before_call is None:
            self.before_call = set(api.getallvehicles())

    def enter(self, actions, api, stage, checkpoint, icons):
        if "drive" in actions.sent or api.getbottargetposition() is not None:
            return
        pos = point(api.getbotposition())
        if not pos or api.getbotinterior() != 0:
            return
        vehicles = api.getallvehicles()
        pins = nearby_pins(pos, checkpoint, icons)
        matches = []
        for key, vehicle in vehicles.items():
            location = position_of(vehicle)
            if (type(key) is not int or key <= 0 or not location or math.dist(pos, location) > 20
                    or abs(pos[2] - location[2]) > 3 or vehicle.get("vehicle_id") != key):
                continue
            if stage == "enter_style_car" and self.car is not None:
                # On returning from the first interior the same car can have a new
                # stream ID. Require its model and the current quest marker.
                if (not self.car[1] or vehicle.get("model_id") != self.car[1]
                        or not any(math.dist(location, p) <= 2.5 for p in pins)):
                    continue
            elif self.car is not None:
                if (key, vehicle.get("model_id")) != self.car:
                    continue
            elif stage == "enter_first":
                marked = any(math.dist(location, p) <= 2.5 for p in pins)
                spawned = (self.before_call is not None and key not in self.before_call
                           and math.dist(pos, location) <= 8)
                if not marked or (self.before_call is not None and not spawned):
                    continue
            else:
                continue
            matches.append((key, vehicle.get("model_id"), location))
        if len(matches) != 1:
            actions.status = "Посадка · жду однозначную метку сюжетной машины"
            return
        key, model, location = matches[0]
        distance = math.dist(pos, location)
        if distance > 3:
            return actions._once("approach_car", lambda: api.MoveToCoord(
                *location, mode="walk", completion_distance=2.0, randomization=0, stop_on_dialog=True),
                "Подход к сюжетной машине")
        def board():
            live = api.getvehicle(key)
            here = point(api.getbotposition())
            target = position_of(live)
            if not here or not target or live.get("model_id") != model or math.dist(here, target) > 3:
                return False
            result = api.setbotvehicle(key, seat_id=0)
            if result is not False:
                self.car = (key, model)
            return result
        return actions._once("drive", board, "Посадка за руль сюжетной машины")

    def at_destination(self, api, gps, stand=None):
        pos = point(api.getbotposition())
        goal = point(gps.get("goal")) or point(stand)
        if not (pos and goal and self.car and api.getbotinterior() == 0):
            return False
        if math.dist(goal, pos) > 9 or abs(goal[2] - pos[2]) > 3:
            return False
        race = gps.get("race")
        return not race or (point(race[0]) is not None and math.dist(pos, race[0]) <= 3)

    def exit_at_shop(self, actions, api, goal):
        if parking_marker(goal):
            self.shop_stop_at = None
            actions.status = "24/7 · видна метка парковки, жду метку двери"
            return
        # Let the last vehicle position settle, including when the server
        # sends remove + replacement in separate updates or provides no GPS.
        now = time.monotonic()
        if self.shop_stop_at is None:
            self.shop_stop_at = now
        if now - self.shop_stop_at < SHOP_STOP_DELAY:
            actions.status = "24/7 · остановился перед выходом из машины"
            return
        return self.exit(actions, api)

    def exit(self, actions, api):
        current = api.getbotvehicle()
        if (self.car and isinstance(current, dict) and current.get("vehicle_id") == self.car[0]
                and current.get("seat_id") == 0 and api.getbottargetposition() is None):
            return actions._once("leave_car", lambda: api.setbotvehicle(0), "Выход из сюжетной машины")
