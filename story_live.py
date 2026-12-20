"""Conservative live actions for the Uncle Slava story."""
from dataclasses import dataclass
import re


TUTORIAL_CONTROL_INTERVAL = 0.25


def tutorial_control_delay(base_delay, *, test_mode, authenticated, active):
    """Cap controller idle time only; leave physics, network pacing and UI timers alone."""
    if test_mode and authenticated and active:
        return min(base_delay, TUTORIAL_CONTROL_INTERVAL)
    return base_delay


def norm(value):
    return ' '.join(re.sub(r'\{[0-9a-fA-F]{6,8}\}', '', str(value or '')).casefold().replace('ё', 'е').split())


@dataclass(frozen=True)
class Action:
    kind: str
    value: int


def vehicle_dialog_action(task, dialog):
    if norm(task) != 'подойти к парковке автомобилей' or not isinstance(dialog, dict):
        return None
    if (dialog.get('dialog_id') in (None, -1, 65535) or dialog.get('dialog_style') not in (2, 4, 5)
            or norm(dialog.get('dialog_title')) != 'вызов транспорта'
            or norm(dialog.get('dialog_button1')) != 'выбрать'):
        return None
    rows = str(dialog.get('dialog_info') or '').replace('\r\n', '\n').splitlines()
    if dialog['dialog_style'] == 5:
        rows = rows[1:]
    matches = []
    for i, row in enumerate(rows):
        fields = [norm(x).strip('«»\"') for x in row.split('\t')]
        if 'ласточка дяди славы' in fields and 'бесплатно' in fields:
            matches.append(i)
    return Action('transport', matches[0]) if len(matches) == 1 else None


def execute(api, action):
    """Return dispatch status, never claim that the quest completed."""
    if not api.is_connected():
        return False
    if action.kind == 'transport':
        return bool(api.SendDialogResponse(r=1, l=action.value))
    return False


def slava_car_task(task):
    return re.sub(r"""[«»“”„"']""", "", norm(task)) == 'сесть в ласточку дяди славы'


def slava_car_candidate(task, vehicles, position):
    if not slava_car_task(task):
        return None
    return unique_tutorial_car(vehicles, position)


def unique_tutorial_car(vehicles, position):
    """The isolated tutorial normally streams just one car, even after re-entry."""
    import math
    def valid_point(point):
        return isinstance(point, (list, tuple)) and len(point) == 3 and all(
            type(v) in (int, float) and math.isfinite(v) for v in point)
    if not valid_point(position) or not isinstance(vehicles, dict):
        return None
    candidates = []
    for vid, car in vehicles.items():
        if type(vid) is not int or not 0 < vid < 65535 or not isinstance(car, dict):
            continue
        point = tuple(car.get(k) for k in ('x', 'y', 'z'))
        if valid_point(point) and math.dist(position, point) <= 40 and abs(position[2] - point[2]) <= 4:
            candidates.append((vid, point))
    return candidates[0] if len(candidates) == 1 else None


def return_car_task(task):
    return norm(task) in ("сесть в автомобиль", "сядьте в автомобиль")


def return_car_candidate(task, vehicles, position, icons, assigned_id=None):
    if not return_car_task(task):
        return None
    return tutorial_return_vehicle(vehicles, position, icons, assigned_id)


def tutorial_return_vehicle(vehicles, position, icons, assigned_id):
    candidate = unique_tutorial_car(vehicles, position)
    if candidate is not None:
        return candidate
    # In a crowded scene keep the stricter check. Never guess between cars.
    if assigned_id is None:
        return None
    return rental_at_marker(vehicles, position, icons, assigned_id)


def rental_at_marker(vehicles, position, icons, assigned_id):
    """Match the current quest GPS marker to the previously rented car.
    Never select unrelated traffic when the marker or vehicle is ambiguous."""
    import math
    def valid(p):
        return isinstance(p, (list, tuple)) and len(p) == 3 and all(
            type(v) in (int, float) and math.isfinite(v) for v in p)
    if (not valid(position)
            or not isinstance(vehicles, dict) or not isinstance(icons, dict)):
        return None
    markers = {tuple(m["position"]) for m in icons.values()
               if isinstance(m, dict) and m.get("type") == 85 and m.get("style") == 0
               and valid(m.get("position")) and math.dist(position, m["position"]) <= 40
               and abs(position[2] - m["position"][2]) <= 4}
    if len(markers) != 1:
        return None
    marker = next(iter(markers))
    candidates = []
    for vid, car in vehicles.items():
        if type(vid) is not int or not 0 < vid < 65535 or not isinstance(car, dict):
            continue
        p = tuple(car.get(k) for k in ("x", "y", "z"))
        if (valid(p) and math.dist(p, marker) <= 8 and math.dist(p, position) <= 40
                and abs(p[2] - marker[2]) <= 4):
            candidates.append((vid, p))
    if assigned_id is not None:
        matches = [item for item in candidates if item[0] == assigned_id]
        if len(matches) == 1:
            return matches[0]
        return None
    return candidates[0] if len(candidates) == 1 else None


VEHICLE_HINT_ID = 21


def vehicle_hint_update(data):
    """Client modals.json: ID 21 is the two-page Vehicle control tutorial."""
    if not isinstance(data, dict):
        return None
    if data.get('o') == 1:
        return 'open' if type(data.get('id')) is int and data['id'] == VEHICLE_HINT_ID else 'other'
    if data.get('c') == 1 and ('id' not in data or data['id'] == VEHICLE_HINT_ID):
        return 'close'
    return None


def answered_transport_dialog(task, dialog, answered):
    """GetDialog caches the last menu; ignore only the exact answered rental menu."""
    return (slava_car_task(task) and isinstance(dialog, dict)
            and isinstance(answered, dict) and dialog == answered
            and vehicle_dialog_action('подойти к парковке автомобилей', dialog) is not None)


def close_vehicle_hint(session):
    """Use the existing reliable modal close format; only after observing ID 21."""
    return bool(session.send_json(87, {'c': 1}, packet_name='interface_vehicle_hint_close'))


def engine_task(task):
    value = norm(task)
    return (slava_car_task(task) or value in (
        'завести двигатель', 'завести двигатель автомобиля', 'запустить двигатель',
        'запустить двигатель автомобиля', 'завести автомобиль', 'заведите двигатель',
        'заведите двигатель автомобиля', 'запустите двигатель автомобиля', 'запустите двигатель',
        'завести мотор', 'отправиться в магазин 24/7', "отправиться в магазин '24/7'",
        'отправиться в магазин «24/7»'))


@dataclass(frozen=True)
class OrdinaryEngineAction:
    kind: str
    value: int
    notification_s: int
    button: int


def engine_notification(task, data, source='call'):
    """Recognize the two supported notification schemas using live field values."""
    if not engine_task(task) or not isinstance(data, dict) or data.get('o') != 1:
        return None
    kind = data.get('t')
    if type(kind) is not int or not 0 <= kind <= 255:
        return None
    if source == 'ordinary':
        text = norm(data.get('i'))
        button_text = norm(data.get('k'))
    elif source == 'call':
        text = norm(str(data.get('h', '')) + ' ' + str(data.get('s', '')))
        button_text = norm(data.get('b'))
    else:
        return None
    if re.search(r'заглушить|выключить|остановить|не завод|не запуска|уже (?:заведен|запущен|работает)', text):
        return None
    start_prompt = re.search(r'(?:завест|заведи|завод|запуст|запуск|включ)[а-я]*.{0,45}(?:двигател|мотор)|(?:двигател|мотор)[а-я]*.{0,45}(?:завест|заведи|запуст|включ)', text)
    # The video shows the warning "Двигатель автомобиля выключен".
    off_warning = re.search(r'(?:двигател|мотор)[а-я]*.{0,35}(?:выключен|заглушен|не работает)', text)
    affirmative = ('да', 'завести', 'запустить', 'включить', '→', '➜', '➤', '›', '»', '>', 'стрелка')
    if not (start_prompt or off_warning):
        return None
    if button_text not in affirmative and not (off_warning and button_text == 'продолжить'):
        return None
    if source == 'call':
        return Action('engine_start', kind)
    notification_s, button = data.get('s'), data.get('b')
    if not all(type(v) is int and 0 <= v <= 2147483647 for v in (notification_s, button)):
        return None
    return OrdinaryEngineAction('engine_start_ordinary', kind, notification_s, button)


def execute_engine(api, action):
    if not api.is_connected() or api.getbotsyncstate() != 'vehicle':
        return False
    if action.kind == 'engine_start':
        api.send_call_notification_response(notification_type=action.value, button=1)
    elif action.kind == 'engine_start_ordinary':
        api.send_notification_response(c=13, notification_type=action.value,
                                       notification_s=action.notification_s, button=action.button)
    else:
        return False
    return True


def engine_command_task(task):
    """Only explicit engine-start quests, never driving or entering a car."""
    return norm(task) in (
        'заведите двигатель автомобиля', 'завести двигатель автомобиля',
        'заведите двигатель', 'завести двигатель',
        'запустите двигатель автомобиля', 'запустить двигатель автомобиля',
        'запустите двигатель', 'запустить двигатель', 'завести автомобиль',
        'завести мотор',
    )


def execute_engine_command(api, task):
    if not engine_command_task(task) or not api.is_connected() or api.getbotsyncstate() != 'vehicle':
        return False
    api.sendchat('/e')
    return True
