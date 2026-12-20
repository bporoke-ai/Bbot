"""Replay nearby segments from the three Slava recordings, one server task at a time."""
import json
import math
import time
from functools import lru_cache
from pathlib import Path

from game_interaction import sync_standing
from story_gps import point

# The last two samples on either side of the 24/7 curb are only 0.23 m apart.
DOOR_TOLERANCE = 0.10
ENTRY_LEGS = {"drive_shop.walk", "enter_shop.walk", "enter_mine.walk"}
EXIT_LEGS = {"exit_shop.walk", "exit_second_shop.walk", "exit_mine.walk"}


@lru_cache(maxsize=1)
def routes():
    # Keep the full frame exports out of worker memory.
    return json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))


class RecordedRoute:
    def __init__(self, clock=None):
        self.clock = clock or time.monotonic
        self.key = None
        self.move_id = None
        self.index = 0
        self.failed = False
        self.transferred = False
        self.vehicle_stop = None
        self.finish = None
        self.status = None

    def _stop_owned(self, api, movement):
        if movement is not None:
            api.StopMoveToCoord(movement_id=movement)
            if self.move_id == movement:
                self.move_id = None

    def stop(self, api):
        self._stop_owned(api, self.move_id)

    def on_transfer(self, api, *, position=None, interior=None):
        """Cancel the old door step before the next movement update in the new world."""
        movement = self.move_id
        entering = self.key in ENTRY_LEGS
        if not (entering or self.key in EXIT_LEGS) or (movement is None and self.finish != "door"):
            return
        # Door steps are at most 15 m. A local correction is not a transfer.
        changed = type(interior) is int and (interior > 0 if entering else interior == 0)
        target = self.requested if movement is not None else routes()[self.key]["points"][-1]
        if changed or (position is not None and math.dist(position, target) > 15):
            self.transferred = True
            self.finish = None
            self._stop_owned(api, movement)

    def sync_marker(self, api):
        """Report a recorded stop before the normal interaction at the marker."""
        if self.transferred or self.finish not in ("door", "interact"):
            return False
        target = routes()[self.key]["points"][-1]
        inside = self.key in EXIT_LEGS or self.key in {"uniform.walk", "deliver_ore.walk", "quit_mine.walk"}
        return sync_standing(api, target, 0.45, inside=inside)

    def fail(self, api, reason):
        self.failed = True
        self.status = "Маршрут · " + reason
        self.stop(api)
        return True

    def repeat_door_approach(self, position):
        """Walk back beyond the curb, then follow the same samples to the door."""
        if self.key != "drive_shop.walk" or self.finish != "door" or self.failed or self.move_id is not None:
            return False
        points = routes()[self.key]["points"]
        for index in range(len(points) - 2, -1, -1):
            if 2.5 <= math.dist(position, points[index]) <= 5:
                self.index = index
                self.finish = None
                return True
        return False

    def tick(self, api, stage, ready, car, *, hired=False, door_target=None, vehicle_target=None):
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
            self.transferred = False
            self.vehicle_stop = None
            self.finish = self.status = None
        leg = routes().get(key)
        if not leg:
            return False
        if not ready:
            self.stop(api)
            return False
        if self.failed:
            return True
        if self.transferred:
            self.status = "Маршрут · переход начался, жду смены задания"
            return True

        vehicle = mode == "vehicle"
        if vehicle:
            door_target = None
            seat = api.getbotvehicle()
            if (not car or not isinstance(seat, dict) or seat.get("seat_id") != 0
                    or seat.get("vehicle_id") != car[0]):
                self.stop(api)
                self.status = "Маршрут · жду водителя сюжетной машины"
                return True

        pos = point(api.getbotposition())
        points = leg["points"]
        # At the shop the door often replaces the parking marker just after
        # stopping. Re-align only if the parking marker remains for two seconds.
        adjust_stop = (key == "drive_style.vehicle" or key == "drive_shop.vehicle" and self.finish
                       and self.clock() - self.arrived_at >= 2)
        if (adjust_stop and self.move_id is None and point(vehicle_target)
                and math.dist(vehicle_target, points[-1]) <= 12 and abs(vehicle_target[2] - points[-1][2]) <= 3):
            self.vehicle_stop = vehicle_target
            if self.finish and pos and math.dist(pos, vehicle_target) > 1.1:
                self.index, self.finish = len(points) - 1, None
        if self.vehicle_stop is not None:
            points = points[:-1] + [self.vehicle_stop]
        if door_target is not None:
            points = points[:-1] + [door_target]
            if self.finish and pos and math.dist(pos, door_target) > DOOR_TOLERANCE:
                self.index = len(points) - 1
                self.finish = None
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
            # A server GPS stop may leave the player beside the recorded path.
            entry = door_target is not None and nearest == len(points) - 1
            if (math.dist(pos, points[nearest]) > (15 if entry else 12 if vehicle else 4)
                    or abs(pos[2] - points[nearest][2]) > (3 if vehicle else 1.6)):
                return False  # Other spawn or interior. Leave live navigation available.
            self.index = nearest
        if self.move_id is not None:
            distance = math.dist(pos, self.requested)
            if distance < self.best - 0.1:
                self.best, self.progress = distance, self.clock()
            if self.clock() - self.progress > 6:
                return self.fail(api, "нет движения к точке " + str(self.index + 1))
            if api.getbottargetposition() is not None:
                return True
            self.move_id = None
            # The quest marker may update while walking towards the recorded door.
            # Check completion against the original command before realigning.
            if distance > self.tolerance:
                return self.fail(api, "движение прервано на точке " + str(self.index + 1))
        if api.getbottargetposition() is not None:
            self.status = "Маршрут · жду завершения текущего движения"
            return True

        approach = door_target is not None
        tolerance = DOOR_TOLERANCE if approach else 1.1 if vehicle else 0.45
        while self.index < len(points):
            target = points[self.index]
            distance = math.dist(pos, target)
            last_step = door_target is not None and self.index == len(points) - 1
            if distance > tolerance:
                break
            self.index += 1
        if self.index == len(points):
            self.finish = leg["finish"]
            self.arrived_at = self.clock()
            self.status = "Маршрут · прибыл, жду действие игры"
            return self.finish != "handoff"
        if (distance > (20 if vehicle else 15 if last_step else 5) or abs(pos[2] - target[2]) > (3.5 if vehicle else 1.8)):
            return self.fail(api, "отклонение от пути, движение остановлено")

        self.requested = target
        self.tolerance = tolerance
        self.best, self.progress = distance, self.clock()
        options = {}
        if approach and key == "drive_shop.walk":
            # 200 ms per movement step. Slow down on the curb and at the door.
            options["movement_direction_control"] = (True, True, 0)
            delay = 0.32 if self.index >= len(points) - 2 else 0.6
        else:
            delay = 1.1 if vehicle else 0.2
        self.move_id = api.MoveToCoord(*target, mode=mode, randomization=0,
                                       coord_delay=delay,
                                       accel_time=0.25, brake_time=0.12,
                                       completion_distance=0.05 if approach else 0.4 if vehicle else 0.18,
                                       stop_on_dialog=True, **options)
        if type(self.move_id) is not int:
            self.move_id = None
            return self.fail(api, "движок отклонил движение")
        kind = "за рулём" if vehicle else "пешком"
        self.status = f"Маршрут · {kind} · точка {self.index + 1}/{len(points)}"
        return True
