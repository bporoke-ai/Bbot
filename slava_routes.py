"""Local footpaths to Дядя Слава, sampled from the player's XYZ display.

The first sample identifies a spawn. The last is where the player stood to
talk, not an estimate of the actor's centre. Numbers here are local route
numbers, never server spawn IDs. Only the worker loop calls SpawnApproach.
"""
import math
import time
from dataclasses import dataclass

from story_gps import point

APPROACH_TASK = "подойти к дяде славе"
ARRIVAL = 0.35
STALL_SECONDS = 3.0
MAX_RETRIES = 2


@dataclass(frozen=True)
class SpawnRoute:
    number: int
    clip: str
    spawn: tuple
    steps: tuple

    @property
    def goal(self):
        return self.steps[-1]


ROUTES = (
    SpawnRoute(1, "1000163725.mp4", (-2161.70, 1557.38, 9.88), (
        (-2163.63, 1556.77, 9.88), (-2167.06, 1554.20, 9.88),
        (-2169.75, 1549.91, 9.88),
    )),
    SpawnRoute(2, "1000163728.mp4", (1802.24, 2524.31, 14.65), (
        (1799.39, 2523.77, 14.53), (1796.92, 2524.95, 14.53),
        (1794.22, 2528.62, 14.54),
    )),
    SpawnRoute(3, "1000163729.mp4", (-2425.60, 190.88, 26.13), (
        (-2427.05, 188.30, 26.13),
    )),
    SpawnRoute(4, "1000163730.mp4", (2742.67, -2445.37, 21.81), (
        (2746.09, -2443.94, 21.81), (2749.16, -2442.65, 21.81),
    )),
    # Waterfront. Descend alongside the railing, round its end, cross the
    # path and climb the open steps to the left of the raised tree bed.
    SpawnRoute(5, "1000163733.mp4", (-2674.32, 2006.45, 11.24), (
        (-2677.32, 2005.84, 11.24), (-2679.50, 2006.31, 10.46),
        (-2681.52, 2006.73, 10.46), (-2683.79, 2006.67, 10.06),
        (-2684.93, 2006.42, 9.66), (-2685.32, 2005.54, 9.66),
        (-2684.10, 2003.90, 9.56), (-2683.30, 2002.20, 9.56),
        (-2683.80, 2000.29, 9.56), (-2683.60, 1999.10, 9.93),
        (-2683.71, 1998.29, 9.98), (-2683.79, 1996.15, 9.99),
        (-2683.99, 1993.90, 9.99), (-2684.93, 1989.16, 9.99),
    )),
    SpawnRoute(6, "1000163734.mp4", (843.84, 793.86, 13.41), (
        (839.33, 795.32, 13.32), (835.22, 796.57, 13.25),
        (833.15, 797.21, 13.21),
    )),
)


def segment_distance(p, start, end):
    delta = [b - a for a, b in zip(start, end)]
    projection = sum((x - a) * d for x, a, d in zip(p, start, delta))
    length_squared = sum(d * d for d in delta)
    if not length_squared:
        return math.dist(p, start)
    fraction = max(0.0, min(1.0, projection / length_squared))
    return math.dist(p, [a + fraction * d for a, d in zip(start, delta)])


def locate(position):
    """Match one local path in 3D, including a late task midway along it."""
    pos = point(position)
    if pos is None:
        return None
    matches = []
    for route in ROUTES:
        distance = math.dist(pos, route.spawn)
        if distance > 30:
            continue
        legs = zip((route.spawn,) + route.steps, route.steps)
        gap, index = min((segment_distance(pos, a, b), i) for i, (a, b) in enumerate(legs))
        if gap <= 1.5:
            matches.append((route, index))
        elif distance <= 5 and abs(pos[2] - route.spawn[2]) <= 1.25:
            matches.append((route, 0))
    return matches[0] if len(matches) == 1 else None


class SpawnApproach:
    """One movement at a time. Never cancel a manual or another stage's move."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._reset(None)

    def _reset(self, spawn):
        self.spawn = spawn
        self.route = None
        self.index = 0
        self.move_id = None
        self.retries = 0
        self.retry_at = 0.0
        self.manual = self.failed = False
        self.ready = False
        self.allow_fallback = False
        self.status = None

    @property
    def arrived(self):
        return self.route is not None and self.index == len(self.route.steps)

    @property
    def goal(self):
        return self.route.goal if self.arrived else None

    def _stop(self, api):
        if self.move_id is not None:
            api.StopMoveToCoord(movement_id=self.move_id)
            self.move_id = None

    def _report(self, message):
        self.status = f"Спавн {self.route.number} · {message}" if self.route else message

    def _retry(self, api, reason, now):
        self._stop(api)
        if self.retries >= MAX_RETRIES:
            self.failed = True
            self._report(f"Точка {self.index+1} · {reason}, маршрут остановлен")
            return
        self.retries += 1
        self.retry_at = now + 0.6
        self._report(f"Точка {self.index+1} · {reason}, повтор {self.retries}/{MAX_RETRIES}")

    def tick(self, api, *, spawn, enabled, manual=False, pause=None):
        """Return a trace line only on status changes. Called outside the worker lock."""
        previous = self.status
        self.ready = False
        self.allow_fallback = False
        try:
            if spawn != self.spawn or not enabled:
                self._stop(api)
                self._reset(spawn)
            if enabled:
                self.manual |= manual
                self._advance(api, pause)
        except Exception as exc:
            self.failed = True
            self._report("Ошибка подбега к Дяде Славе · " + type(exc).__name__)
        return self.status if self.status != previous else None

    def _advance(self, api, pause):
        if self.failed or self.manual:
            self._stop(api)
            if self.manual:
                self._report("Ручное управление")
            return
        pos = point(api.getbotposition())
        if pos is None or api.getbotinterior() != 0:
            self._stop(api)
            self._report("Жду координаты на улице")
            return
        if pause or api.getbotsyncstate() != "onfoot":
            self._stop(api)
            self._report(pause or "Жду выхода из транспорта")
            return
        if self.route is None:
            match = locate(pos)
            if not match:
                self.allow_fallback = True
                self.status = None
                return
            self.route, self.index = match
        if self.arrived:
            # The worker refreshes nearby labels on the arrival tick. Only
            # expose readiness on the next tick, after a fresh position check.
            self.ready = math.dist(pos, self.goal) <= ARRIVAL
            self._report("Точка у Дяди Славы достигнута" if self.ready
                         else "Персонаж отошёл от точки у Дяди Славы")
            return

        now = self.clock()
        target = self.route.steps[self.index]
        dist = math.dist(pos, target)
        start = self.route.steps[self.index - 1] if self.index else self.route.spawn
        if segment_distance(pos, start, target) > 5.0 or abs(pos[2] - target[2]) > 2.0:
            self._stop(api)
            self.failed = True
            self._report("Персонаж вне маршрута, движение остановлено")
            return
        active = api.getbottargetposition()
        if active is not None:
            if self.move_id is None or point(active) is None or math.dist(active, target) > 0.1:
                self.move_id = None
                self._report("Жду окончания другого движения")
            elif dist < self.best_distance - 0.1:
                self.best_distance, self.progress_at = dist, now
            elif now - self.progress_at >= STALL_SECONDS:
                self._retry(api, "нет движения", now)
            return
        if dist <= ARRIVAL:
            self.move_id = None
            self.index += 1
            self.retries = 0
            self.retry_at = 0.0
            if self.arrived:
                self._report("Точка у Дяди Славы достигнута")
                return
            target = self.route.steps[self.index]
            dist = math.dist(pos, target)
        elif self.move_id is not None:
            self.move_id = None
            self._retry(api, "движение прервано", now)
            return
        if now < self.retry_at:
            return

        # PyRakBR has one on-foot mode. With the worker's 0.2 s scheduler
        # a 0.82 m step gives about 4.1 m/s on a straight stretch.
        movement = api.MoveToCoord(
            *target, mode="walk", movement_keys_mode="always",
            movement_direction_control=(True, True, 0), coord_delay=0.82,
            accel_time=0.25, brake_time=0.18, completion_distance=0.1,
            stop_on_dialog=True, randomization=0,
        )
        if type(movement) is not int or movement <= 0:
            self._retry(api, "движок отклонил движение", now)
            return
        self.move_id = movement
        self.best_distance, self.progress_at = dist, now
        self._report(f"Бегу к Дяде Славе · точка {self.index+1}/{len(self.route.steps)}")
