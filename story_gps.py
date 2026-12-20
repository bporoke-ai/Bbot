"""Live quest marker tracking. No straight-line navigation to distant map pins.

The engine exposes checkpoint/map icon events but not a road graph. A race
checkpoint is treated as an ordered intermediate waypoint, not a final goal.
Only short segments are attempted; obstacles cannot be checked by this engine.
"""
import math

DRIVE_TASKS = frozenset({"drive_shop", "drive_style", "drive_fuel", "leave_fuel",
                         "drive_arzamas", "drive_mine", "return_final"})
SHORT_DRIVES = DRIVE_TASKS - {"drive_style"}
SHORT_WALKS = {"canister", "enter_shop", "repair_buy", "exit_second_shop", "enter_mine",
               "uniform", "deliver_ore", "quit_mine", "exit_mine"}

MAX_SEGMENT = 25.0
MAX_HEIGHT = 4.0
ARRIVAL = 1.0

def point(value):
    if (isinstance(value, (tuple, list)) and len(value) == 3
        and all(type(v) in (int,float) and math.isfinite(v) for v in value)):
        return tuple(value)
    return None

class GPSFeed:
    """Called under the worker's existing lock. Stage-scoped live snapshots."""
    def __init__(self):
        self.stage = None
        self.checkpoint = None
        self.race = None
        self.race_radius = ARRIVAL
        self.icons = {}
        self.walked = set()

    def enter(self, stage):
        if stage != self.stage:
            self.stage = stage
            self.checkpoint = self.race = None
            self.race_radius = ARRIVAL
            self.icons.clear()
            self.walked.clear()

    def set_checkpoint(self, value):
        if self.stage is not None:
            self.checkpoint = point(value[:3]) if isinstance(value, (tuple, list)) else None

    def next_walk(self):
        if self.stage in SHORT_WALKS and self.checkpoint not in self.walked:
            return self.checkpoint

    def set_race(self, value):
        if self.stage in DRIVE_TASKS:
            self.race = (point(value.get("position")), point(value.get("next"))) if value else None
            if self.race and self.race[0] is None:
                self.race = None
            radius = value.get("radius") if value else None
            self.race_radius = min(5.0, max(ARRIVAL, radius)) if type(radius) in (int,float) and math.isfinite(radius) else ARRIVAL

    def set_icon(self, icon_id, value):
        self.icons.pop(icon_id, None)
        if self.stage in DRIVE_TASKS and value and value.get("type") == 85 and value.get("style") == 0:
            p = point(value.get("position"))
            if p is not None:
                self.icons[icon_id] = p

    def snapshot(self):
        # A map icon alone is only a candidate, not confirmed road geometry.
        icons = tuple(set(self.icons.values()))
        goal = self.checkpoint if self.stage in DRIVE_TASKS else None
        if goal is None and len(icons) == 1:
            goal = icons[0]
        return {"stage":self.stage, "goal":goal, "checkpoint":self.checkpoint,
                "race":self.race, "race_radius":self.race_radius,
                "ambiguous": self.checkpoint is None and len(icons)>1}

class LiveGPSDriver:
    def __init__(self):
        self.stage = None
        self.current = None
        self.expected = None
        self.reached = False
        self.radius = ARRIVAL
        self.owned = False
        self.short_target = None
        self.short_sent = set()
        self.failed = None
        self.goal = None
        self.status = "GPS: ожидание метки"

    def stop(self, api):
        if self.owned:
            if api.getbottargetposition() is not None:
                api.StopMoveToCoord()
            self.owned = False

    def enter(self, api, stage):
        if stage != self.stage:
            self.stop(api)
            self.stage = stage
            self.current = self.expected = self.goal = None
            self.short_target = None
            self.short_sent.clear()
            self.reached = False
            self.radius = ARRIVAL
            self.failed = None
            self.status = "GPS: ожидание метки"

    def _fail(self, api, reason):
        self.stop(api)
        self.failed = self.status = reason
        return reason

    def _short_leg(self, api, position, target):
        """Fallback outside a recording. A map icon alone cannot start a drive."""
        if target != self.short_target:
            self.stop(api)
            self.short_target = target
        if target is None:
            self.status = ("GPS · есть цель, жду контрольную точку" if self.goal else
                           "GPS · жду дорожную метку")
            return None
        distance = math.dist(position, target)
        if distance <= ARRIVAL:
            self.stop(api)
            self.short_sent.add(target)
            self.status = "GPS · контрольная точка достигнута"
            return None
        if distance > MAX_SEGMENT or abs(position[2] - target[2]) > MAX_HEIGHT:
            self.stop(api)
            self.status = "GPS · жду более близкую контрольную точку"
            return None
        if api.getbottargetposition() is not None:
            return None
        if target in self.short_sent:
            self.owned = False
            self.status = "GPS · движение прервано, жду новую точку"
            return None
        self.short_sent.add(target)
        result = api.MoveToCoord(*target, mode="vehicle", stop_on_dialog=True,
                                 completion_distance=0.8, randomization=0)
        if result is False:
            return self._fail(api, "GPS · движок отклонил движение")
        self.owned = True
        self.status = "GPS · еду к контрольной точке " + str(target)
        return self.status

    def tick(self, api, stage, position, ready, live):
        self.enter(api, stage)
        if stage not in DRIVE_TASKS:
            return None
        if self.failed:
            return None
        position = point(position)
        if not ready or position is None or not live or live.get("stage") != stage:
            self.stop(api)
            self.status = "GPS: ожидание автомобиля и метки текущего задания"
            return None
        self.goal = point(live.get("goal"))
        race = live.get("race")
        if not race and self.current is None and stage in SHORT_DRIVES:
            return self._short_leg(api, position, point(live.get("checkpoint")))
        if not race:
            if self.current is not None and not self.reached:
                if math.dist(position, self.current) <= self.radius:
                    self.reached = True
                else:
                    return self._fail(api, "GPS: метка исчезла до прибытия")
            self.stop(api)
            self.status = ("GPS: метка назначения получена; дорожные точки не переданы"
                           if self.goal is not None else "GPS: ожидание дорожной метки")
            return None
        target, hint = map(point, race)
        radius = live.get("race_radius", ARRIVAL)
        radius = min(5.0, max(ARRIVAL, radius)) if type(radius) in (int,float) and math.isfinite(radius) else ARRIVAL
        if target is None:
            return self._fail(api,"GPS: некорректная дорожная метка")
        if self.current != target:
            if self.current is not None:
                if not self.reached and math.dist(position,self.current)>self.radius:
                    return self._fail(api,"GPS: новая метка до достижения предыдущей")
                if self.expected is None or math.dist(target,self.expected)>2.0:
                    return self._fail(api,"GPS: нарушен порядок дорожных меток")
            self.stop(api)
            self.current, self.expected, self.reached = target, hint, False
            self.radius = radius
        # A repeated update may supply the next waypoint. Never drive to it
        # until it becomes the current checkpoint on the server.
        elif hint is not None:
            self.expected = hint
        distance = math.dist(position,target)
        if distance <= ARRIVAL:
            self.stop(api)
            if not self.reached:
                self.reached = True
                self.status = "GPS: дорожная метка достигнута, ждём следующую"
                return self.status
            return None
        if self.reached:
            return self._fail(api,"GPS: автомобиль удалился от достигнутой метки")
        if distance > MAX_SEGMENT or abs(position[2]-target[2]) > MAX_HEIGHT:
            return self._fail(api,"GPS: нет безопасного короткого дорожного участка")
        active = api.getbottargetposition()
        if self.owned:
            if active is not None:
                return None
            return self._fail(api,"GPS: движение прервано до достижения метки")
        if active is not None:
            self.status = "GPS: ожидается завершение другого движения"
            return None
        result = api.MoveToCoord(*target, mode="vehicle", stop_on_dialog=True,
                                 completion_distance=0.8, randomization=0)
        if result is False:
            return self._fail(api,"GPS: движок отклонил движение")
        self.owned = True
        self.status = "GPS: движение к серверной дорожной метке " + str(target)
        return self.status
