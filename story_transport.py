"""Parking and the assigned tutorial car. Never choose the nearest arbitrary vehicle."""
import math
import re
import time

from story_gps import point
from story_guard import free_option, task_key
from story_kiosk import START
from story_routes import routes
from story_shop import parking_marker

ENTER_CAR = {"enter_first", "enter_style_car", "enter_second_car", "enter_return_car"}
ENGINE_STAGES = {"enter_first", "start_engine", "drive_shop"}
# From the driver prompt to the single /e in 1000164314 (81.548 to 86.082 in the capture).
ENGINE_PROMPT_DELAY = 4.53
# The door replaces the parking pin at 153.690, the driver exits at 154.318.
SHOP_STOP_DELAY = 0.63
# Standing position at the parking prompt, part 1, 00:36.
PARKING = (2747.90, -2424.08, 21.83)


def engine_button(data, *, ordinary):
    """Read an explicit start button. The informational >> banner still uses /e."""
    kind = data.get("t")
    if (data.get("o") != 1 or data.get("c") or type(kind) is not int or not 0 <= kind <= 255
            or not free_option(data)):
        return None
    if not ordinary and task_key(data.get("h")) not in ("", "двигатель", "мотор", "транспорт", "автомобиль"):
        return None
    text = task_key(data.get("i" if ordinary else "s")).strip(" .!?")
    button = task_key(data.get("k" if ordinary else "b"))
    off = re.fullmatch(r"(?:двигатель|мотор)(?: автомобиля)? (?:выключен|заглушен|не работает)", text)
    start = re.fullmatch(r"(?:(?:вы )?хотите )?(?:завести|запустить|включить|заведите|запустите) "
                         r"(?:двигатель|мотор)(?: автомобиля)?", text)
    if not (off or start) or (button not in ("да", "завести", "запустить", "включить", "→", "➜", "➤", "›", ">")
                              and not (off and button == "продолжить")):
        return None
    if not ordinary:
        return kind, None, 1
    source, key = data.get("s"), data.get("b")
    if all(type(n) is int and 0 <= n < 2**31 for n in (source, key)):
        return kind, source, key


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
        self.parked = None
        self.style_driving = False
        self.return_since = None
        self.return_move = None
        self.walk_attempts = self.board_attempts = 0
        self.retry_at = self.next_walk = 0.0
        self.return_error = None
        self.return_state = "жду машину"
        self.driver_confirmed_at = None
        self.engine_prompt_seen = False
        self.engine_sent_at = None
        self.engine_status = None
        self.engine_error = None
        self.shop_stop_at = None
        self.walk_stop = None

    def answer_engine(self, api, prompt):
        # The prompt and /e are alternatives. Reserve the one start attempt
        # before handing off, including when the transport raises an error.
        if self.engine_sent_at is not None or not api.session.connected or not self.driving_assigned(api):
            return False
        self.engine_sent_at = time.monotonic()
        self.engine_error = "Двигатель · не удалось отправить ответ на запуск"
        if prompt.send(api) is False:
            return False
        self.engine_error = None
        self.engine_status = f"Машина ID {self.car[0]} · отправлен ответ на запуск двигателя"
        return True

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
        # The server may put the player on foot before the local exit request.
        if stage == "drive_shop":
            self.parked = self.car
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
            return "Двигатель · жду задание ехать в 24/7"
        if time.monotonic() - self.engine_sent_at < 1:
            return "Двигатель · жду перед выездом"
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

    def driving_assigned(self, api):
        if not self.car or api.getbotsyncstate() not in ("vehicle", "driver", "invehicle"):
            return False
        seat = api.getbotvehicle()
        return (isinstance(seat, dict) and seat.get("vehicle_id") == self.car[0]
                and seat.get("seat_id") == 0)

    def stop_return(self, api):
        movement, self.return_move = self.return_move, None
        if movement is not None and api.getbottargetposition() is not None:
            api.StopMoveToCoord(movement_id=movement)

    def needs_style_boarding(self, api):
        """The shop call may lead straight to the styling task, without a seat task."""
        return (not self.style_driving and self.parked is not None and self.parked == self.car
                and api.getbotinterior() == 0 and api.getbotsyncstate() == "onfoot")

    def _return_to_car(self, api, current):
        # The shop can remove the car from the stream, and its icon is optional.
        # Neither the door marker nor another car of the same model identifies it.
        now = time.monotonic()
        if self.return_since is None:
            self.return_since = now
        if self.return_error:
            return self.return_error
        if not self.parked or self.parked != self.car:
            self.stop_return(api)
            self.return_error = "нет подтверждённой машины при выходе"
            return self.return_error
        key, model = self.parked
        if now - self.return_since >= 30:
            self.stop_return(api)
            self.return_error = (f"таймаут 30 с · подходов {self.walk_attempts}, "
                                 f"посадок {self.board_attempts} · {self.return_state}")
            return self.return_error
        if api.getbotinterior() != 0:
            self.stop_return(api)
            return "жду выхода из интерьера"
        if self.driving_assigned(api):
            self.stop_return(api)
            return "за рулём, жду задания на стайлинг"
        if api.getbotsyncstate() != "onfoot":
            return "жду пешего режима или места водителя этой машины"
        seat = api.getbotvehicle()
        if isinstance(seat, dict) and seat.get("vehicle_id"):
            return "жду синхронизации занятого места"
        if now < self.retry_at:
            return "жду результата посадки"
        live = api.getvehicle(key)
        here, target = point(api.getbotposition()), position_of(live)
        if (not target or live.get("vehicle_id") != key or live.get("model_id") != model
                or not here or math.dist(here, target) > 40 or abs(here[2] - target[2]) > 4):
            self.stop_return(api)
            return "жду появления машины и координат на одном уровне"
        if api.getbottargetposition() is not None:
            return "жду окончания подхода"
        self.return_move = None
        if not current():
            return "управление приостановлено"
        if math.dist(here, target) > 3:
            if now < self.next_walk:
                return "жду обновления позиции"
            if self.walk_attempts >= 3:
                self.return_error = "не удалось подойти за три попытки"
                return self.return_error
            self.walk_attempts += 1
            self.next_walk = now + 2.5
            movement = api.MoveToCoord(*target, mode="walk", completion_distance=1.5,
                                       randomization=0, stop_on_dialog=True)
            if type(movement) is int:
                self.return_move = movement
            return f"подход {self.walk_attempts}/3"
        if self.board_attempts >= 2:
            self.return_error = "посадка не подтверждена за две попытки"
            return self.return_error
        # PyRakBR records the seat before switching to driver sync, normally after 3 s.
        self.board_attempts += 1
        self.retry_at = now + 5
        accepted = api.setbotvehicle(key, seat_id=0)
        result = "запрос отправлен" if accepted else "запрос отклонён"
        return f"посадка {self.board_attempts}/2 · {result}"

    def enter(self, actions, api, stage, checkpoint, icons, *, current=lambda: True):
        if stage != actions.stage:
            return
        if stage == "enter_style_car" or (stage == "drive_style" and self.needs_style_boarding(api)):
            self.return_state = self._return_to_car(api, current)
            label = f"машина ID {self.parked[0]} · " if self.parked else ""
            message = "24/7 · " + label + self.return_state
            if message != actions.status:
                actions.status = message
                return message
            return
        if stage not in ENTER_CAR or "drive" in actions.sent or api.getbottargetposition() is not None:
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
            if self.car is not None:
                if (key, vehicle.get("model_id")) != self.car:
                    continue
            elif stage == "enter_first":
                marked = any(math.dist(location, p) <= 2.5 for p in pins)
                spawned = (self.before_call is not None and key not in self.before_call
                           and math.dist(pos, location) <= 8)
                # In the isolated tutorial a newly spawned car may have no GPS
                # pin. The free rental selection and a unique new ID are required.
                if self.before_call is not None and not spawned:
                    continue
                if not marked and (pins or not spawned):
                    continue
            else:
                continue
            matches.append((key, vehicle.get("model_id"), location))
        if len(matches) != 1:
            actions.status = "Посадка · жду однозначную метку сюжетной машины"
            return
        key, model, location = matches[0]
        distance = math.dist(pos, location)
        if not current():
            return
        if distance > 3:
            return actions._once("approach_car", lambda: api.MoveToCoord(
                *location, mode="walk", completion_distance=2.0, randomization=0, stop_on_dialog=True),
                "Подход к сюжетной машине")
        def board():
            live = api.getvehicle(key)
            here = point(api.getbotposition())
            target = position_of(live)
            if (not here or not target or live.get("vehicle_id") != key or live.get("model_id") != model
                    or math.dist(here, target) > 3 or not current()):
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

    def exit_for_walk(self, actions, api, checkpoint):
        """Wait for a stable stop by the next walking leg or its live checkpoint."""
        pos = point(api.getbotposition())
        if (not pos or api.getbotinterior() != 0 or not self.driving_assigned(api)
                or api.getbottargetposition() is not None):
            self.walk_stop = None
            return
        start = routes()[actions.stage + ".walk"]["points"][0]
        target = point(checkpoint)
        nearby = target and math.dist(pos, target) <= 40 and abs(pos[2] - target[2]) <= 4
        if not nearby and (math.dist(pos, start) > 12 or abs(pos[2] - start[2]) > 4):
            self.walk_stop = None
            actions.status = "Выход из машины · жду метку текущего задания рядом"
            return
        now = time.monotonic()
        if (self.walk_stop is None or self.walk_stop[0] != actions.stage
                or math.dist(pos, self.walk_stop[1]) > .5):
            self.walk_stop = actions.stage, pos, now
        if now - self.walk_stop[2] < 1:
            actions.status = "Выход из машины · жду остановки"
            return
        return self.exit(actions, api)

    def exit(self, actions, api):
        current = api.getbotvehicle()
        if (self.car and isinstance(current, dict) and current.get("vehicle_id") == self.car[0]
                and current.get("seat_id") == 0 and api.getbottargetposition() is None):
            # setbotvehicle(0) clears the live seat immediately, before the interior event.
            if actions.stage in ("drive_shop", "medkit_buy"):
                self.parked = self.car
            return actions._once("leave_car", lambda: api.setbotvehicle(0), "Выход из сюжетной машины")
