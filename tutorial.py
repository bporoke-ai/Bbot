"""Conservative tutorial decisions based on observed quest and NPC text."""
import math
import re
from story_gps import point as xyz


def normalize(text):
    return " ".join(re.sub(r"\{[0-9a-fA-F]{6,8}\}", "", str(text or "")).casefold().replace('"', "'").replace("«", "'").replace("»", "'").split())


APPROACH_TASK = "подойти к дяде славе"
RETURN_TASK = "вернуться к дяде славе"
SLAVA_TASKS = {APPROACH_TASK, RETURN_TASK}
KIOSK_TASK = "перекусить в уличном киоске"
TUTORIAL_HINT_INTERFACE = 87
WALK_TASKS = SLAVA_TASKS | {
    "подойти к парковке автомобилей",
    "войти в магазин '24/7'",
    "выйти из магазина '24/7'",
    "войти в шахту",
    "переодеться в рабочую форму",
    "уволиться с работы и сдать форму",
    "выйти из шахты",
}


def npc_answer(task, name, choices):
    if normalize(task) not in SLAVA_TASKS or normalize(name) != "дядя слава | обучение":
        return None
    if not isinstance(choices, (list, tuple)) or len(choices) != 1:
        return None
    button = choices[0]
    if isinstance(button, dict) and normalize(button.get("text")) == "хорошо" and type(button.get("key")) is int and button["key"] >= 0:
        return button["key"]
    return None


def walk_target(task, checkpoint, position, sync_state, frozen):
    if normalize(task) not in WALK_TASKS or sync_state != "onfoot" or frozen is True:
        return None
    if not isinstance(checkpoint, (tuple, list)) or len(checkpoint) < 3 or not isinstance(position, (tuple, list)) or len(position) != 3:
        return None
    point = tuple(checkpoint[:3])
    if not all(type(v) in (float, int) and math.isfinite(v) for v in (*position, *point)):
        return None
    distance = math.dist(position, point)
    max_distance = 100 if normalize(task) == RETURN_TASK else 40
    if not 1.0 < distance <= max_distance or abs(position[2] - point[2]) > 4:
        return None
    return point


def is_slava_label(text):
    return normalize(text) in {"дядя слава", "дядя слава подойдите для взаимодействия"}


def slava_positions(labels):
    for label in labels:
        if isinstance(label, dict) and is_slava_label(label.get("text")):
            pos = xyz(label.get("position"))
            if pos is not None:
                yield pos


def slava_marker(icons, labels, position=None, radius=40):
    """Find a unique server marker corroborated by the named NPC's 3D label."""
    matches = list(slava_positions(labels))
    if position is not None:
        if xyz(position) is None:
            return None
        matches = [point for point in matches if math.dist(position, point) <= radius
                   and abs(position[2] - point[2]) <= 4]
    if len(matches) != 1:
        return None
    candidates = []
    for marker in icons.values():
        if marker.get("type") != 85 or marker.get("style") != 0:
            continue
        point = marker.get("position")
        if not isinstance(point, (tuple, list)) or len(point) != 3:
            continue
        if not all(type(v) in (float, int) and math.isfinite(v) for v in point):
            continue
        if math.dist(point, matches[0]) <= 4:
            candidates.append(point)
    if len(candidates) != 1:
        return None
    return candidates[0], matches[0]


def slava_map_target(task, icons, labels, position, sync_state, frozen):
    if normalize(task) not in SLAVA_TASKS:
        return None
    match = slava_marker(icons, labels, position, 100 if normalize(task) == RETURN_TASK else 40)
    if match is None:
        return None
    # Approach the same point used for the interaction radius. A floating
    # name label can be over a metre away from the floor marker.
    return walk_target(task, match[0], position, sync_state, frozen)


def slava_return_target(task, icons, labels, position, sync_state, frozen, previous_point=None):
    """Prefer a live NPC marker; if its label is out of range, match the
    current marker to the NPC point confirmed earlier in this session."""
    if normalize(task) != RETURN_TASK:
        return None
    match = slava_marker(icons, labels, position, 100)
    if match is not None:
        return walk_target(task, match[0], position, sync_state, frozen)
    if not isinstance(previous_point, (tuple, list)) or len(previous_point) != 3:
        return None
    if not all(type(v) in (int, float) and math.isfinite(v) for v in previous_point):
        return None
    candidates = []
    for marker in icons.values():
        point = marker.get("position")
        if (marker.get("type") == 85 and marker.get("style") == 0
                and isinstance(point, (tuple, list)) and len(point) == 3
                and all(type(v) in (int, float) and math.isfinite(v) for v in point)
                and math.dist(previous_point, point) <= 4):
            candidates.append(point)
    return walk_target(task, candidates[0], position, sync_state, frozen) if len(candidates) == 1 else None


def slava_interaction_ready(task, icons, labels, position):
    """Both visits need a current map marker corroborated by the NPC label."""
    if normalize(task) not in SLAVA_TASKS or xyz(position) is None:
        return False
    match = slava_marker(icons, labels, position)
    return match is not None and math.dist(position, match[0]) <= 1.0


def kiosk_marker(task, icons, pickups, position=None):
    """Match the kiosk pickup on this spawn even if the icon is above the floor."""
    if normalize(task) != KIOSK_TASK or (position is not None and xyz(position) is None):
        return None
    markers = [xyz(m.get("position")) for m in icons.values()
               if isinstance(m, dict) and m.get("type") == 85 and m.get("style") == 0]
    matches = []
    for pickup_id, pickup in pickups.items():
        if type(pickup_id) is not int or pickup_id < 0 or not isinstance(pickup, dict):
            continue
        if pickup.get("model_id") != 19132 or pickup.get("spawn_type") != 23:
            continue
        location = xyz(tuple(pickup.get(axis) for axis in ("x", "y", "z")))
        if location is None or (position is not None and
                (math.dist(position, location) > 40 or abs(position[2] - location[2]) > 4)):
            continue
        for marker in markers:
            if (marker and math.dist(marker[:2], location[:2]) <= 1.5
                    and abs(marker[2] - location[2]) <= 2):
                matches.append((pickup_id, marker, location))
                break
    return matches[0] if len(matches) == 1 else None


def parking_marker(task, icons, previous_slava=None):
    """Find a unique live parking quest marker, excluding the previous NPC."""
    if normalize(task) != "подойти к парковке автомобилей":
        return None
    if not isinstance(icons, dict):
        return None
    candidates = []
    for marker in icons.values():
        if not isinstance(marker, dict) or marker.get("type") != 85 or marker.get("style") != 0:
            continue
        point = marker.get("position")
        if not isinstance(point, (tuple, list)) or len(point) != 3:
            continue
        if not all(type(v) in (float, int) and math.isfinite(v) for v in point):
            continue
        candidates.append(tuple(point))
    if len(candidates) != 1:
        return None
    point = candidates[0]
    if (isinstance(previous_slava, (tuple, list)) and len(previous_slava) == 3
            and all(type(v) in (float, int) and math.isfinite(v) for v in previous_slava)
            and math.dist(previous_slava, point) <= 4):
        return None  # The old NPC marker may still be visible.
    return point


def parking_map_target(task, icons, position, sync_state, frozen, previous_slava=None):
    """Use a unique nearby live parking quest marker, never recorded coordinates."""
    return walk_target(task, parking_marker(task, icons, previous_slava), position, sync_state, frozen)


def parking_interaction_ready(task, icons, position, previous_slava=None):
    """Require the current quest and arrival at its unique live marker."""
    point = parking_marker(task, icons, previous_slava)
    return (point is not None and isinstance(position, (list, tuple))
            and len(position) == 3
            and all(type(v) in (float, int) and math.isfinite(v) for v in position)
            and math.dist(position, point) <= 1.0)


def task_key(text):
    return normalize(text).replace("ё", "е").replace("’", "'").replace("“", "'").replace("”", "'")


def skip_label(text):
    value = task_key(text)
    return any(s in value for s in ("пропуст", "пропуск", "сократ", "прекратить обучение",
                                     "закончить обучение", "завершить обучение", "stopq"))
