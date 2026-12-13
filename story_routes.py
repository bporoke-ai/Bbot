"""Replay nearby segments from the three Slava recordings, one server task at a time."""
import json
import math
import time
from functools import lru_cache
from pathlib import Path

from story_gps import point


@lru_cache(maxsize=1)
def routes():
    # Keep the full frame exports out of worker memory.
    return json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))


class RecordedRoute:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.key = None
        self.move_id = None
        self.index = 0
        self.failed = False
        self.finish = None
        self.status = None

    def stop(self, api):
        if self.move_id is not None:
            api.StopMoveToCoord(movement_id=self.move_id)
            self.move_id = None

    def fail(self, api, reason):
        self.failed = True
        self.status = "Маршрут · " + reason
        self.stop(api)
        return True

    def tick(self, api, stage, ready, car, *, hired=False):
        """Return True while the recording owns movement or its arrival action.

        A pause preserves the cursor. A new task or change of transport selects
        a new leg. Never pick another nearest point mid-route, even on a loop.
        """
        sync = api.getbotsyncstate()
        mode = {"onfoot": "walk", "vehicle": "vehicle", "driver": "vehicle",
                "invehicle": "vehicle"}.get(sync)
        name = "dig" if stage == "uniform" and hired else stage
        key = f"{name}.{mode}"
        if key != self.key:
            self.stop(api)
            self.key = key
            self.index = None
            self.failed = False
            self.finish = self.status = None
        leg = routes().get(key)
        if not leg:
            return False
        if not ready:
            self.stop(api)
            return False
        if self.failed:
            return True

        vehicle = mode == "vehicle"
        if vehicle:
            seat = api.getbotvehicle()
            if (not car or not isinstance(seat, dict) or seat.get("seat_id") != 0
                    or seat.get("vehicle_id") != car[0]):
                self.stop(api)
                self.status = "Маршрут · жду водителя сюжетной машины"
                return True

        pos = point(api.getbotposition())
        points = leg["points"]
        if not pos:
            self.stop(api)
            self.status = "Маршрут · жду координаты"
            return True
        if self.finish:
            # Door/vehicle transitions can arrive before the next task.
            if math.dist(pos, points[-1]) > (2 if vehicle else 1):
                return False
            return self.finish != "handoff"

        if self.index is None:
            nearest = min(range(len(points)), key=lambda i: math.dist(pos, points[i]))
            if (math.dist(pos, points[nearest]) > (12 if vehicle else 4)
                    or abs(pos[2] - points[nearest][2]) > (3 if vehicle else 1.6)):
                return False  # Other spawn or interior. Leave live navigation available.
            self.index = nearest
        if self.move_id is not None:
            distance = math.dist(pos, points[self.index])
            if distance < self.best - 0.1:
                self.best, self.progress = distance, self.clock()
            if self.clock() - self.progress > 6:
                return self.fail(api, "нет движения к точке " + str(self.index + 1))
            if api.getbottargetposition() is not None:
                return True
            self.move_id = None
            if distance > (1.1 if vehicle else 0.45):
                return self.fail(api, "движение прервано на точке " + str(self.index + 1))
        if api.getbottargetposition() is not None:
            self.status = "Маршрут · жду завершения текущего движения"
            return True

        while self.index < len(points):
            target = points[self.index]
            distance = math.dist(pos, target)
            if distance > (1.1 if vehicle else 0.45):
                break
            self.index += 1
        if self.index == len(points):
            self.finish = leg["finish"]
            self.status = "Маршрут · прибыл, жду действие игры"
            return self.finish != "handoff"
        if (distance > (20 if vehicle else 5) or abs(pos[2] - target[2]) > (3.5 if vehicle else 1.8)):
            return self.fail(api, "отклонение от пути, движение остановлено")

        self.best, self.progress = distance, self.clock()
        self.move_id = api.MoveToCoord(*target, mode=mode, randomization=0,
                                       coord_delay=1.1 if vehicle else 0.2,
                                       accel_time=0.25, brake_time=0.12,
                                       completion_distance=0.4 if vehicle else 0.18,
                                       stop_on_dialog=True)
        if type(self.move_id) is not int:
            self.move_id = None
            return self.fail(api, "движок отклонил движение")
        kind = "за рулём" if vehicle else "пешком"
        self.status = f"Маршрут · {kind} · точка {self.index + 1}/{len(points)}"
        return True
