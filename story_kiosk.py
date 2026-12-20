"""Quest-local food menu and footpath. IDs always come from the current UI or configuration."""
import json
import math
import re
import time

from game_interaction import CONTEXT_INTERACTION
from story_gps import point
from tutorial import KIOSK_TASK, kiosk_marker, normalize, slava_positions

INTERACTION_DELAY = 0.6
MENU_TIMEOUT = 4.0
MAX_REQUESTS = 4
ARRIVAL = 0.35
COUNTER_ARRIVAL = 0.15
PICKUP_ALIGNMENT = 0.8
# Observed at the kiosk step with {"o": 1, "id": ...}. The video shows a guide here.
KIOSK_GUIDE_INTERFACE = 87
GUIDE_CLOSE_PACKET = "interface_tutorial_guide_close"
FOOD_GUIDE_ID = 23
GUIDE_MENU_WAIT = 3.0
GUIDE_ID = re.compile(r"[A-Za-z0-9_.-]{1,48}")

# Player positions in 1000163617.mp4, 00:10–00:15. Only this spawn has a recorded kiosk.
START = (2748.46, -2442.06, 21.81)
PATH = ((2748.44, -2439.89, 21.81), (2747.09, -2431.48, 21.81),
        (2744.60, -2429.13, 21.82), (2744.26, -2428.93, 21.82))
COUNTER_ROTATION = 58.58
FOODS = ("сосиска в тесте", "хот-дог", "чебурек", "пирожок")
TITLES = {"меню ларька", "уличный киоск", "киоск", "ларек", "ларёк"}
HINT_BUTTONS = {"понятно", "хорошо", "далее", "закрыть", "ок"}
RUBLES = r"(?:₽|р\.?|руб(?:\.|лей|ля)?)"
PRICE = re.compile(r"(\d{1,8})\s*" + RUBLES + r"?")
ROW = re.compile(r"(?:\d+[.)]\s*)?(" + "|".join(FOODS) + r")\s+(?:[-–—]\s*)?(\d{1,8})\s*" + RUBLES + r"?")


def close_tutorial_guide(api):
    """Use the guide's delivery rule while retaining PyRakBR's onSendJSON callback."""
    return api.session.send_json(KIOSK_GUIDE_INTERFACE, {"c": 1}, packet_name=GUIDE_CLOSE_PACKET)


def food_choice(rows, cap, *, tutorial_tea=False):
    """Prefer the recorded dish, otherwise the cheapest available solid food."""
    if not isinstance(rows, list) or (cap is not None and (type(cap) is not int or cap <= 0)):
        return None
    options, tea, seen, duplicates = [], [], set(), set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        item_id = row.get("id", row.get("item_id"))
        if type(item_id) is not int or item_id <= 0:
            continue
        if item_id in seen:
            duplicates.add(item_id)
        seen.add(item_id)
        name = normalize(row.get("name", row.get("title", row.get("n")))).replace("хот дог", "хот-дог")
        price = row.get("price", row.get("cost"))
        if isinstance(price, str):
            match = PRICE.fullmatch(normalize(price))
            price = int(match[1]) if match else None
        if (row.get("currency") != "RUB_GAME"
                or type(price) is not int or price <= 0 or (cap is not None and price > cap)
                or row.get("disabled") or row.get("premium") or row.get("donate")
                or not row.get("available", True) or not row.get("enabled", True)
                or row.get("item_id", item_id) != item_id):
            continue
        if name in FOODS:
            options.append((name != FOODS[0], price, item_id, name))
        elif tutorial_tea and name == "чай" and price == 30:
            tea.append((price, item_id, name))
    if not options and len(tea) == 1 and tea[0][1] not in duplicates:
        return tea[0]
    best = min((o for o in options if o[2] not in duplicates), default=None)
    return best[1:] if best else None


def food_dialog_row(title, body, style, first, cap):
    if title not in TITLES or style not in (2, 4, 5) or first != "купить":
        return None
    lines = body.splitlines()[int(style == 5):]
    rows = []
    for i, line in enumerate(lines):
        match = ROW.fullmatch(normalize(line).replace("хот дог", "хот-дог"))
        if match:
            rows.append(dict(name=match[1], price=int(match[2]), id=i + 1, currency="RUB_GAME"))
    choice = food_choice(rows, cap)
    return choice[1] - 1 if choice else None


def menu_rows(data):
    """Only SHOP_FOOD may supply the in-game currency context without a row currency."""
    cur = data.get("currency", "RUB_GAME")
    if cur != "RUB_GAME" or data.get("premium") or data.get("donate"):
        return []
    for section in (data, data.get("data"), data.get("menu")):
        if isinstance(section, list):
            section = {"items": section}
        if not isinstance(section, dict):
            continue
        for key in ("items", "products", "foods", "list", "it"):
            if key not in section:
                continue
            rows = section[key]
            if (not isinstance(rows, list) or cur != "RUB_GAME"
                    or section.get("currency", cur) != "RUB_GAME" or section.get("premium") or section.get("donate")):
                return []
            return [dict(row, currency=row.get("currency", cur)) for row in rows if isinstance(row, dict)]
    return None


def decode_food_rows(payload):
    """Read list-only SHOP_FOOD messages that PyRakBR's dict parser drops."""
    if not 6 <= len(payload) <= 16_390:
        return None
    size = int.from_bytes(payload[2:6], "little")
    if size != len(payload) - 6:
        return None
    body = payload[6:].lstrip()
    if not body.startswith(b"["):
        return None
    try:
        rows = json.loads(body.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError):
        return None
    if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
        return None
    return rows


def hint_button(api, draws, *, before_guide=None):
    """Only a live food guide can authorize its bottom-centre TextDraw."""
    if not draws:
        return None
    title = [i for i, (text, _) in draws.items() if normalize(text) == "еда и голод"]
    if title:
        if len(title) != 1:
            return None
        header = api.gettextdraw(title[0])
        if not isinstance(header, dict) or normalize(header.get("text")) != "еда и голод":
            return None
    elif before_guide is None:
        return None
    matches = []
    for key, (label, selectable) in draws.items():
        # Interface 87 can supply the title itself. In that case only consider
        # controls that appeared with the guide, never a pre-existing HUD button.
        if before_guide is not None and key in before_guide:
            continue
        name = normalize(label).rstrip(".!")
        if not selectable or name not in HINT_BUTTONS | {""}:
            continue
        live = api.gettextdraw(key)
        if not isinstance(live, dict) or not live.get("selectable"):
            continue
        x, y = live.get("x"), live.get("y")
        if (normalize(live.get("text")).rstrip(".!") == name
                and type(x) in (float, int) and type(y) in (float, int)
                and 240 <= x <= 400 and 300 <= y <= 448):
            matches.append(key)
    return matches[0] if len(matches) == 1 else None


def near(pos, target):
    return target and math.dist(pos, target) <= 40 and abs(pos[2] - target[2]) <= 4


def kiosk_target(pos, icons, labels, pickups, checkpoint, previous=None, recorded=False):
    """Find the walk target and the live pickup that belongs to it."""
    npcs = list(slava_positions(labels))
    if point(previous):
        npcs.append(previous)
    if math.dist(pos, START) < 30:
        npcs.append(START)
    def usable(p):
        return near(pos, p) and all(math.dist(p[:2], npc[:2]) > 3 for npc in npcs)
    markers = {key: m for key, m in icons.items() if isinstance(m, dict)
               and m.get("type") == 85 and m.get("style") == 0 and usable(point(m.get("position")))}
    pair = kiosk_marker(KIOSK_TASK, markers, pickups, pos)
    if pair:
        return pair[2], pair[0], "метка и точка взаимодействия"
    named = [point(l.get("position")) for l in labels if isinstance(l, dict)
             and normalize(l.get("text")).replace("ё", "е") in TITLES]
    named = [p for p in named if usable(p)]
    pin = point(checkpoint[:3]) if isinstance(checkpoint, (tuple, list)) else None
    unique = {tuple(m["position"]) for m in markers.values()}
    if len(named) == 1:
        anchor, source = named[0], "вывеска"
    elif usable(pin) and (not unique or sum(math.dist(pin, p) < 2 for p in unique) == 1):
        anchor, source = pin, "метка задания"
    elif len(unique) == 1:
        anchor, source = unique.pop(), "метка карты"
    elif recorded and near(pos, PATH[-1]):
        anchor, source = PATH[-1], "точка у прилавка из записи"
    else:
        return None, None, None

    # The pickup model and type can differ between servers. If both are
    # unfamiliar, require a unique match right at the kiosk anchor.
    markers_near_anchor = [p for p in unique if math.dist(p[:2], anchor[:2]) <= 2
                           and abs(p[2] - anchor[2]) <= 2]
    reference_points = [anchor]
    if len(markers_near_anchor) == 1:
        reference_points.append(markers_near_anchor[0])
    aligned, nearby = [], []
    for pickup_id, pickup in pickups.items():
        if type(pickup_id) is not int or pickup_id < 0 or not isinstance(pickup, dict):
            continue
        known_model = pickup.get("model_id") == 19132
        known_type = pickup.get("spawn_type") == 23
        location = point([pickup.get(axis) for axis in ("x", "y", "z")])
        if not usable(location):
            continue
        if any(math.dist(location[:2], p[:2]) <= PICKUP_ALIGNMENT and abs(location[2] - p[2]) <= 1.5
               for p in reference_points):
            aligned.append((location, pickup_id))
        if not (known_model or known_type):
            continue
        match_radius = 3.5 if known_model and known_type else 2
        if math.dist(location[:2], anchor[:2]) <= match_radius and abs(location[2] - anchor[2]) <= 2:
            nearby.append((location, pickup_id))
    candidates = aligned if aligned else nearby
    if len(candidates) == 1:
        location, pickup_id = candidates[0]
        return location, pickup_id, source + " и точка взаимодействия"
    target = (anchor[0], anchor[1], pos[2]) if source == "вывеска" else anchor
    return target, None, source


class KioskRun:
    """One per quest, never shared between bots. Only the worker loop calls the game API."""
    version = 4

    def __init__(self, previous=None, send_request=None, *, story=False):
        self.previous = point(previous)
        self.send_request = send_request
        self.story = story
        self.hand_position = self.hand_time = None
        self.guide_position = None
        self.before_guide = None
        self.counter_pickup = None
        self.retry_accepted = False
        self.menu_retried = False
        self.guide_reopened = False
        self.open = self.closed = self.plain = False
        self.balance_menu = False
        self.opened_at = self.next_try = 0.0
        self.rows = None
        self.path_index = self.retries = 0
        self.requests = set()
        self.last_request = None
        self.last_pickup = None
        self.last_button = None
        self.menu_packets = 0
        self.packets_before_guide = 0
        self.menu_events = 0
        self.food_notice_at = None
        self.food_hint = None
        self.guide_id = None
        self.guide_open = False
        self.guide_close_sent = False
        self.guide_close_confirmed = False
        self.retry_after_guide = False
        self.target_status = None
        self.move_id = self.destination = None
        self.standing_at = None
        self.standing_since = 0.0
        self.recorded = bool(self.previous and math.dist(START, self.previous) <= 3)
        self.hint_at = self.buy_at = None
        self.unsafe = False
        self.generation = 0
        self.status = "Ищу киоск рядом со спавном"
        self.last_progress = self.remaining = 0.0

    def describe(self):
        if self.closed:
            menu = "меню закрыто"
        elif not self.open:
            menu = "меню еды пока не получено"
        elif self.rows is None:
            menu = "меню открыто без списка блюд"
        elif not self.rows:
            menu = "нет распознанных строк меню"
        else:
            menu = f"строк в меню {len(self.rows)}"
        if self.food_notice_at is not None and not self.open and not self.closed:
            menu += ", игра предложила выбрать еду"
        summary = f"Попыток открыть киоск {len(self.requests)} · {menu}"
        if self.last_request:
            summary += f" · последнее действие {self.last_request}"
        return summary

    def receive(self, data):
        self.menu_events += 1
        if data.get("o") == 0 or data.get("c") == 1 and data.get("o") != 1:
            if not self.open and self.food_notice_at is None and not self.guide_close_sent:
                # The server may clear the GUI while streaming in the area.
                # A close with no previous open should not stop the approach.
                return
            self.generation += 1
            self.open, self.closed, self.plain, self.rows = False, True, False, None
            self.balance_menu = False
            self.food_notice_at = None
            self.unsafe = False
            return
        self.generation += 1
        # Respect a currency sent before the list, even if a later page omits it.
        if data.get("currency", "RUB_GAME") != "RUB_GAME" or data.get("premium") or data.get("donate"):
            self.unsafe = True
        rows = [] if self.unsafe else menu_rows(data)
        if data.get("o") == 1:
            if not self.open:
                self.opened_at = time.monotonic()
            if self.open and set(data) == {"o"}:
                return
            self.open, self.closed = True, False
            self.rows = rows
            self.plain = set(data) == {"o"}
            # The raksamp recording also has a client-side menu with balance only.
            self.balance_menu = (self.story and set(data) == {"o", "m"} and type(data["o"]) is int
                                 and type(data["m"]) is int and data["m"] >= 30)
        elif not self.closed and (self.open or rows is not None):
            if not self.open:
                self.opened_at = time.monotonic()
            self.open, self.plain = True, False
            self.balance_menu = False
            if rows is not None or any(k in data for k in ("currency", "premium", "donate")):
                self.rows = rows or []

    def receive_notification(self, data):
        if data.get("c") == 1 and data.get("o") != 1:
            self.food_hint = None
            return
        if data.get("o") != 1:
            return
        self.receive_food_notice(data.get("i"))
        text = normalize(data.get("i"))
        args = (data.get("t"), data.get("s"), data.get("b"))
        if (("еда и голод" in text or normalize(data.get("title")) == "еда и голод")
                and ("инвентар" in text or text.rstrip(".!") == "еда и голод")
                and normalize(data.get("k")).rstrip(".!") in HINT_BUTTONS
                and all(type(value) is int and value >= 0 for value in args)):
            self.food_hint = args
        else:
            self.food_hint = None

    def receive_food_notice(self, text):
        phrase = normalize(text).replace(",", "").rstrip(".!")
        if (self.requests and not self.closed and self.food_notice_at is None
                and phrase == "выберите что покушать в местном ларьке"):
            self.food_notice_at = time.monotonic()
            self.generation += 1

    def receive_guide(self, data):
        if data.get("c") == 1 and data.get("o") != 1 and self.guide_open:
            self.guide_open = False
            self.guide_close_confirmed = True
            self.generation += 1
            return f"Киоск · игра закрыла подсказку {KIOSK_GUIDE_INTERFACE}"
        if data.get("o") != 1 or "id" not in data:
            return None
        if set(data) != {"o", "id"} and data["id"] not in (FOOD_GUIDE_ID, str(FOOD_GUIDE_ID)):
            return None
        guide_id = data["id"]
        if not (type(guide_id) is int and 0 <= guide_id <= 2**31 - 1
                or isinstance(guide_id, str) and GUIDE_ID.fullmatch(guide_id)):
            return None
        food = guide_id in (FOOD_GUIDE_ID, str(FOOD_GUIDE_ID))
        # A new response to the second hand press can re-open the guide.
        # Repeated packets from a single press never require another close.
        if self.menu_retried and food and not self.guide_reopened:
            self.guide_reopened = True
            self.guide_close_sent = False
        elif self.guide_open and str(self.guide_id) == str(guide_id):
            return None
        self.guide_position = None
        if (food and self.last_button == CONTEXT_INTERACTION
                and self.hand_time is not None and 0 <= time.monotonic() - self.hand_time <= MENU_TIMEOUT):
            self.guide_position = self.hand_position
        self.packets_before_guide = self.menu_packets
        self.guide_open = True
        self.guide_id = guide_id
        self.guide_close_confirmed = False
        self.generation += 1
        return f"Киоск · получена подсказка {KIOSK_GUIDE_INTERFACE}, ID {guide_id}"

    def dismiss_guide(self, api, now):
        if not self.guide_open or self.open or self.closed or self.food_notice_at is not None:
            return False
        result = close_tutorial_guide(api)
        if result is not False:
            self.next_try = now + GUIDE_MENU_WAIT
            self.retry_after_guide = self.guide_id not in (FOOD_GUIDE_ID, str(FOOD_GUIDE_ID))
            self.guide_close_sent = True
        return result

    def counter_blocker(self, api, pos):
        if not pos:
            return "нет координат персонажа"
        if api.getbotsyncstate() != "onfoot" or (self.guide_position and api.getbotinterior() != 0):
            return "персонаж не у уличного прилавка"
        if api.getbottargetposition() is not None:
            return "персонаж ещё движется"
        # Map and pickup coordinates can disappear or change height when the
        # interface opens. Compare to the actual position of the original press.
        origin = self.guide_position or point(self.standing_at)
        if not origin:
            return "нет позиции нажатия у прилавка"
        if math.dist(pos, origin) > 0.5:
            return "персонаж отошёл от места нажатия"
        return None

    def client_order_at(self, api, now, current, delivered):
        """Use the original counter only. Delivery is not proof of a purchase."""
        if (not self.story or not self.guide_position or self.counter_pickup is None
                or not self.guide_close_sent or self.guide_reopened
                or self.guide_id not in (FOOD_GUIDE_ID, str(FOOD_GUIDE_ID))
                or now < self.next_try
                or self.open or self.closed or self.unsafe or self.food_hint or self.food_notice_at is not None
                or self.menu_events or self.menu_packets):
            return None
        generation = self.generation
        if self.menu_retried:
            if not self.retry_accepted:
                return None
            due = self.next_try
        else:
            # Acknowledged interaction + food guide + vanished pickup. Allow
            # the same time for a delayed menu without a second hand press.
            if not delivered or not delivered(self.counter_pickup):
                return None
            due = self.next_try + MENU_TIMEOUT
        if now > due + MENU_TIMEOUT:
            return None
        pickups = api.getallpickups()
        if (not isinstance(pickups, dict) or self.counter_pickup in pickups
                or self.counter_blocker(api, point(api.getbotposition()))
                or (current and not current()) or self.generation != generation
                or self.menu_packets or self.menu_events or self.food_hint):
            return None
        return due

    def retry_menu(self, api, now, current=None):
        """Recover once at the original counter, including servers without a close echo."""
        if (self.menu_retried or self.open or self.closed or self.unsafe or self.food_notice_at is not None
                or self.menu_packets != self.packets_before_guide or self.food_hint or now < self.next_try
                or len(self.requests) >= MAX_REQUESTS
                or self.guide_id not in (FOOD_GUIDE_ID, str(FOOD_GUIDE_ID))):
            return None
        generation = self.generation
        pos = point(api.getbotposition())
        reason = self.counter_blocker(api, pos)
        if reason:
            return "Киоск · " + reason
        if self.guide_position and self.guide_close_sent:
            # An observed guide after the context button ties this spot to the kiosk.
            # The game can remove the pickup and map icon as it opens that guide.
            button = CONTEXT_INTERACTION
        else:
            if (not self.guide_close_confirmed or self.last_pickup is None
                    or self.last_button not in (self.last_pickup, CONTEXT_INTERACTION)):
                return None
            pickup = api.getallpickups().get(self.last_pickup)
            if not isinstance(pickup, dict):
                return None
            location = point([pickup.get(k) for k in ("x", "y", "z")])
            if not location or math.dist(pos, location) > 1.5:
                return None
            button = self.last_button
        if (generation != self.generation or self.menu_packets != self.packets_before_guide or self.food_hint
                or (current and not current())):
            return None
        self.menu_retried = True
        return self.request(api, "interact_after_guide", button, pos, now)

    def request(self, api, action, pickup_id, pos, now, pickup=None):
        # Store the position before the engine call, which may synchronously deliver UI 87.
        if action == "interact" and pickup_id == CONTEXT_INTERACTION:
            self.hand_position, self.hand_time = point(pos), now
        else:
            self.hand_position = self.hand_time = None
        self.requests.add((action, pickup_id))
        if pickup is not None:
            self.last_pickup = pickup
        self.next_try = now + MENU_TIMEOUT
        label = {"interact": "взаимодействие", "pickup": "вход в точку",
                 "interact_after_guide": "повторное взаимодействие после подсказки"}[action]
        if action != "pickup":
            self.retry_after_guide = False
            self.last_button = pickup_id
        self.last_request = f"{label} ID {pickup_id}, XYZ {tuple(round(v, 2) for v in pos)}"
        if self.send_request:
            result = self.send_request(api, action, pickup_id)
        elif action == "pickup":
            result = api.SendPickup(pickup_id)
        else:
            result = api.pickup_interact(pickup_id)
        if action == "interact_after_guide":
            self.retry_accepted = result is not False
        return f"Киоск · {label} ID {pickup_id}, жду меню"

    def stop(self, api):
        if self.move_id is not None:
            api.StopMoveToCoord(movement_id=self.move_id)
            self.move_id = None

    def _walk(self, api, pos, target, source, now):
        left = math.dist(pos, target)
        active = api.getbottargetposition()
        if active is not None:
            if self.move_id is None or point(active) != self.destination:
                self.move_id = None
                return "Киоск · жду завершения другого движения"
            if left < self.remaining - 0.1:
                self.remaining, self.last_progress = left, now
            elif now - self.last_progress > 3:
                self.stop(api)
                self.retries += 1
            return self.status
        if self.move_id is not None:
            self.move_id = None
            self.retries += 1
        if self.retries > 2:
            return "Киоск · путь прерван, проверьте препятствие"
        movement = api.MoveToCoord(*target, mode="walk", stop_on_dialog=True, randomization=0,
                                   completion_distance=0.1, coord_delay=0.82,
                                   movement_keys_mode="always", movement_direction_control=(True, True, 0))
        if type(movement) is not int or movement <= 0:
            self.retries += 1
            return "Киоск · движение отклонено движком"
        self.move_id, self.destination = movement, target
        self.remaining, self.last_progress = left, now
        return f"Бегу к киоску · {source}, {left:.1f} м"

    def approach(self, api, icons, labels, checkpoint, ready, now, draws=None):
        pos = point(api.getbotposition())
        if not ready or not pos or api.getbotinterior() != 0 or api.getbotsyncstate() != "onfoot":
            self.stop(api)
            self.standing_at = None
            return "Киоск · жду управления персонажем на улице"
        if math.dist(pos, START) <= 3:
            self.recorded = True
        elif math.dist(pos, PATH[-1]) <= COUNTER_ARRIVAL:
            self.recorded, self.path_index = True, len(PATH)
        target, pickup, source = kiosk_target(pos, icons, labels, api.getallpickups(),
                                              checkpoint, self.previous, self.recorded)
        if now < self.next_try:
            return self.status
        if pickup is None and self.last_pickup is not None:
            self.stop(api)
            self.standing_at = None
            if ("interact_after_guide", CONTEXT_INTERACTION) in self.requests:
                return "Киоск · после повторного нажатия игра не прислала меню"
            return f"Киоск · после запроса точка {self.last_pickup} больше не видна, меню не получено"
        arrival = COUNTER_ARRIVAL
        if self.recorded and (target is None or math.dist(target, PATH[-1]) <= 2):
            while self.path_index < len(PATH):
                threshold = ARRIVAL if self.path_index < len(PATH) - 1 else COUNTER_ARRIVAL
                if math.dist(pos, PATH[self.path_index]) > threshold:
                    break
                self.path_index += 1
                self.retries = 0
            if self.path_index < len(PATH):
                target = PATH[self.path_index]
                arrival = threshold
                source = f"точка {self.path_index+1}/{len(PATH)}"
            elif pickup is None or ((self.retry_after_guide
                                     or ("interact", pickup) not in self.requests
                                     or ("interact", CONTEXT_INTERACTION) not in self.requests)
                                    and math.dist(target[:2], PATH[-1][:2]) <= 0.6
                                    and abs(target[2] - PATH[-1][2]) <= 1.5):
                target = PATH[-1]
                source = "точка у прилавка"
        if not near(pos, target):
            self.stop(api)
            self.standing_at = None
            self.target_status = None
            return "Киоск · нет однозначной метки в пределах 40 м"
        self.target_status = f"{source}, XYZ {tuple(round(v, 2) for v in target)}"
        if pickup is not None:
            self.target_status += f", точка ID {pickup}"
        if self.destination != target and self.move_id is not None:
            self.stop(api)
        if math.dist(pos, target) > arrival:
            self.standing_at = None
            return self._walk(api, pos, target, source, now)
        self.stop(api)
        if api.getbottargetposition() is not None:
            self.standing_at = None
            return "Киоск · жду остановки у прилавка"
        if self.standing_at != target:
            self.standing_at, self.standing_since = target, now
            if target == PATH[-1]:
                rotate = getattr(api, "setbotrotation", None)
                if callable(rotate):
                    rotate(COUNTER_ROTATION)
        if now - self.standing_since < INTERACTION_DELAY:
            return "Киоск · в точке у прилавка, жду синхронизации"
        if self.open or self.closed:
            return self.status
        if len(self.requests) >= MAX_REQUESTS:
            return "Киоск · меню не получено, см. «ЛОГ» → «Подробно»"

        # Try both choices of interaction while the pickup still exists.
        # In a live run an ordinary pickup removed the point before the
        # contextual button could be tried.
        options = [("interact", CONTEXT_INTERACTION)]
        if pickup is not None:
            options.insert(0, ("interact", pickup))
            options.append(("pickup", pickup))
        if (self.retry_after_guide and self.last_button is not None
                and self.last_button in (pickup, CONTEXT_INTERACTION)):
            options.insert(0, ("interact_after_guide", self.last_button))
        for action, pickup_id in options:
            request = (action, pickup_id)
            if request in self.requests:
                continue
            if action == "interact" and pickup_id == CONTEXT_INTERACTION:
                self.before_guide = frozenset(draws or ())
                if pickup is not None and ("interact", pickup) in self.requests:
                    self.counter_pickup = pickup
            return self.request(api, action, pickup_id, pos, now, pickup)
        if pickup is None:
            return "Киоск · меню не открылось, точка не распознана"
        return "Киоск · меню не получено, см. «ЛОГ» → «Подробно»"
