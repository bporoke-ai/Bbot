"""LevelUP actions. Fail closed on ambiguous UI, route or inventory data.
No teleport, no paid case opening, no automatic resumption.
"""
import json
import math
import re
import time
from pathlib import Path
from game_interaction import standing_at, sync_standing
from story_guard import free_option, skip_label, task_key
from story_gps import DRIVE_TASKS, LiveGPSDriver
from story_mine import MineController
from story_kiosk import GUIDE_MENU_WAIT, FOOD_GUIDE_ID, HINT_BUTTONS, KIOSK_GUIDE_INTERFACE, PRICE, food_choice, food_dialog_row, hint_button
from story_interfaces import MenuControls
from story_shop import MEDKIT_COUNTER, SHOP_EXIT, SHOP_EXITS, shop_pickup

BUY_TASKS = {"medkit_buy": ("аптечка",),
             "repair_buy": ("ремонтный набор",)}
SHOP_TITLE = "магазин 24/7"
MEDKIT_ID = 22
MEDKIT_PRICE = 300
REPAIR_MAX_PRICE = 790
USE_ITEM = 19
MEDKIT_USE_DELAY = 1.8  # raksamp/story_medkit.py, from the full interface 33 snapshot
MEDKIT_HOLD = 2.0
MEDKIT_MENU_WAIT = 2.0
MEDKIT_ANIMATION = 6.0
INVENTORY_WAIT = 10.0
STAGE_STATUS = {
    "approach": "Ищу Дядю Славу на спавне",
    "kiosk": "Ищу киоск рядом со спавном",
    "return_first": "Возвращаюсь к Дяде Славе",
    "parking": "Ищу метку парковки",
    "start_engine": "Жду посадки за руль для запуска двигателя",
    "medkit_buy": "Ищу прилавок с аптечкой в 24/7",
    "repair_buy": "Ищу прилавок с ремонтным набором в 24/7",
    "enter_shop": "Ищу вход в 24/7",
    "exit_shop": "Ищу выход из магазина",
    "exit_second_shop": "Ищу выход из магазина",
    "drive_style": "Ищу маршрут к стайлинг-центру",
    "refuel": "Жду меню заправки",
    "canister": "Ищу точку покупки канистры",
    "enter_mine": "Ищу вход в шахту и прораба",
    "uniform": "Жду предложения о работе шахтёром",
    "deliver_ore": "Ищу метку сдачи руды",
    "quit_mine": "Жду диалог с прорабом",
    "exit_mine": "Ищу выход из шахты",
    "gift": "Жду учебный подарок или список кейсов",
}
for car_stage in ("enter_first", "enter_style_car", "enter_second_car", "enter_return_car"):
    STAGE_STATUS[car_stage] = "Нужна посадка в сюжетный автомобиль"

ITEM_TASKS = {"medkit_use": ("medkit", "аптечка"),
              "canister_use": ("canister_item", "канистра с бензином"),
              "repair_use": ("repair_item", "ремонтный набор")}


def packed_medkit(items):
    """Interface 33 sends five integers per item. Slot is field 3, not the row index."""
    if not items or len(items) % 5 or any(type(v) is not int for v in items):
        return None
    slots = items[2::5]
    if min(slots) < 0 or max(slots) > 255 or len(set(slots)) != len(slots):
        return None
    matches = [i for i in range(0, len(items), 5) if items[i] == MEDKIT_ID]
    if len(matches) != 1 or items[matches[0] + 1] <= 0:
        return None
    return MEDKIT_ID, items[matches[0] + 2]


def named_inventory_item(items, name, cfg):
    """Use only a unique server-provided name and explicit id/slot fields,
    or an independently verified item mapping. No icon/slot guessing."""
    if not isinstance(items, list) or not items:
        return None
    if name == "аптечка" and not isinstance(items[0], dict):
        return packed_medkit(items)
    mapped = isinstance(cfg, dict) and type(cfg.get("id")) is int
    id_keys = ("ga", "item_id", "id")
    slot_keys = ("s", "position", "slot")
    if mapped:
        id_key, slot_key = cfg.get("id_key"), cfg.get("slot_key")
        if not isinstance(id_key, str) or not isinstance(slot_key, str) or id_key == slot_key:
            return None
        id_keys, slot_keys = (id_key,), (slot_key,)
    match, occupied = None, set()
    for row in items:
        if not isinstance(row, dict):
            return None
        slots = [row[k] for k in slot_keys if k in row]
        if slots:
            if (any(type(x) is not int or x < 0 or x != slots[0] for x in slots)
                    or slots[0] in occupied):
                return None
            occupied.add(slots[0])
        ids = [row[k] for k in id_keys if k in row]
        names = [re.sub(r"\s*\(\s*[1-9]\d*\s*ед\.?\s*\)$", "", clean(row[k]))
                 for k in ("name", "title", "item_name", "n") if isinstance(row.get(k), str)]
        candidate = cfg["id"] in ids if mapped else name in names
        if not candidate:
            continue
        if (match is not None or not ids or not slots or any(n != name for n in names)
                or any(type(x) is not int or x <= 0 or x != ids[0] for x in ids)
                or any(type(row[k]) is not int or row[k] <= 0 for k in ("count", "quantity", "qty") if k in row)):
            return None
        match = ids[0], slots[0]
    return match


def read_health(api):
    """HP is optional telemetry. A missing reading must not trigger another use."""
    try:
        hp = api.getbothealth()
    except (AttributeError, TypeError, ValueError, RuntimeError, OSError):
        return None
    return hp if type(hp) in (int, float) and 0 <= hp <= 100 else None


class MedkitPress:
    """Headless client's long press, bound to one personal inventory snapshot.

    PyRakBR exposes item actions, not touch events or a popup notification.
    Only selecting a menu entry sends an action to the game.
    """
    # Only include known context actions with matching PyRakBR names and IDs.
    # This client does not provide an exchange entry for individual items.
    entries = ((USE_ITEM, "use_item", "Использовать"), (18, "delete_item", "Удалить"))

    def __init__(self, items, match):
        self.items = items
        self.match = match
        self.started = time.monotonic()
        self.menu = {}
        self.menu_opened = None
        self.status = f"Аптечка · удерживаю слот {match[1]}"

    @classmethod
    def options(cls, api):
        actions = getattr(api, "INVENTORY_ITEM_ACTIONS", None)
        if not isinstance(actions, dict):
            return {}
        return {label: code for code, name, label in cls.entries if actions.get(code) == name}

    def select_use(self, api):
        now = time.monotonic()
        if now - self.started < MEDKIT_HOLD:
            return None
        options = self.options(api)
        if "Использовать" not in options:
            self.menu = {}
            self.menu_opened = None
            self.status = "Аптечка · в меню Bbot недоступно «Использовать»"
            return None
        if options != self.menu:
            self.menu = options
            self.menu_opened = now
            labels = " / ".join(f"«{label}»" for label in options)
            self.status = f"Аптечка · меню Bbot для слота {self.match[1]} · {labels}"
            return None
        if now - self.menu_opened >= MEDKIT_MENU_WAIT:
            return self.menu["Использовать"]


class MedkitUse:
    """Track the request separately from the game's notice, HP and quest update."""
    def __init__(self, slot, before, window=None):
        self.slot = slot
        self.window = window
        self.close_sent = False
        self.close_failed = False
        self.before = before
        self.after = None
        self.requested_at = time.monotonic()
        self.confirmed_at = None
        self.notice = False
        self.advanced = False

    def needs_close(self, menus):
        return (menus.stage == "exit_shop" and self.window is not None
                and menus.personal_window is self.window and not self.close_sent)

    def waiting_to_close(self, menus):
        if menus.stage != "exit_shop" or not menus.inventory_open:
            return False
        return self.window is not menus.personal_window or not self.close_sent or self.close_failed

    def close_inventory(self, api, menus, current):
        """Only close the personal window that supplied this use, once on EXIT."""
        if (api.getbotsyncstate() != "onfoot" or api.getbotinterior() != 1
                or not current() or not self.needs_close(menus)):
            return None
        self.close_sent = True
        try:
            self.close_failed = not api.session.send_json(33, {"t": 16}, packet_name="interface_inventory_close")
        except Exception:
            self.close_failed = True
            raise
        return ("Инвентарь · движок отклонил закрытие, закройте окно вручную" if self.close_failed
                else "Инвентарь · после лечения отправлено закрытие")

    def observe(self, api, stage, notice):
        if stage not in ("medkit_use", "exit_shop"):
            return None
        now = time.monotonic()
        self.notice = self.notice or notice
        self.advanced = self.advanced or stage == "exit_shop"
        if self.confirmed_at is None and (self.notice or self.advanced):
            self.confirmed_at = now
        if self.confirmed_at is None or now - self.confirmed_at < MEDKIT_ANIMATION:
            hp = read_health(api)
            if hp is not None:
                self.after = hp
            if self.advanced:
                return "Аптечка · жду окончания анимации лечения"

    def describe(self):
        result = [f"Аптечка · слот {self.slot}"]
        if self.notice:
            result.append("игра подтвердила применение")
        if self.advanced:
            result.append("получено задание на выход")
        elif time.monotonic() - self.requested_at >= INVENTORY_WAIT:
            result.append("задание не сменилось, повтор отключён")
        else:
            result.append("жду смены задания")
        if self.before is not None and self.after is not None:
            result.append(f"HP {self.before:g} → {self.after:g}")
        if self.close_sent:
            result.append("закрытие не отправлено" if self.close_failed else "отправлено закрытие инвентаря")
        return " · ".join(result)


def fuel_quote(menu, max_cost):
    """Normalized quote from a verified fuel-menu adapter, never video constants."""
    if (not isinstance(menu, dict) or menu.get("currency") != "RUB_GAME"
            or any(menu.get(k) for k in ("premium", "donate", "disabled"))
            or not menu.get("available", True) or not menu.get("enabled", True)):
        return None
    grade = menu.get("recommended")
    liters = menu.get("liters")
    unit_price = menu.get("unit_price")
    total = menu.get("total")
    if (grade not in ("АИ-92", "АИ-95", "АИ-98", "АИ-100", "ДТ")
        or any(type(x) is not int or x <= 0 for x in (liters, max_cost))
        or any(type(x) is not int or x < 0 for x in (unit_price, total))
        or liters > 200 or total != liters * unit_price or total > max_cost):
        return None
    return grade, liters, total


def clean(value):
    return task_key(value).strip(" .:!")

def active_dialog(dialog):
    if not isinstance(dialog, dict) or dialog.get("dialog_id") in (None, -1, 65535):
        return False
    return not (dialog.get("dialog_id") == 0 and dialog.get("dialog_style") == 0
                and all(isinstance(dialog.get(k), str) and not dialog[k].strip()
                        for k in ("dialog_title", "dialog_info", "dialog_button1", "dialog_button2")))


def tutorial_case(name):
    return clean(name) in ("кейс 'бомжа'", "кейс бомжа")


def dialog_choice(stage, dialog, food_max_cost=100):
    if not active_dialog(dialog):
        return None
    title = clean(dialog.get("dialog_title"))
    body = str(dialog.get("dialog_info") or "")
    first = clean(dialog.get("dialog_button1"))
    second = clean(dialog.get("dialog_button2"))
    if any(skip_label(x) for x in (title, body, first, second)):
        return None
    style = dialog.get("dialog_style")
    if stage == "kiosk":
        if (title == "еда и голод" and style == 0
                and first in HINT_BUTTONS and not second
                and "инвентар" in clean(body) and "голод" in clean(body)):
            return {"r": 1, "i": ""}
        row = food_dialog_row(title, body, style, first, food_max_cost)
        return {"r": 1, "l": row} if row is not None else None
    if (stage == "parking" and title == "вызов транспорта" and first == "выбрать"
            and style in (2, 4, 5)):
        rows = body.splitlines()[int(style == 5):]
        options = [i for i, row in enumerate(rows) if re.fullmatch(
            r"(?:\d+[.)]? )?(?:ласточка дяди славы|'ласточка дяди славы') бесплатно(?: вызвать)?", clean(row))]
        return {"r": 1, "l": options[0]} if len(options) == 1 else None
    if stage in BUY_TASKS and title == SHOP_TITLE and first == "купить" and style in (2,4,5):
        rows = body.replace("\r\n","\n").split("\n")
        if style == 5:
            rows = rows[1:]
        matches = []
        for i, row in enumerate(rows):
            line = re.sub(r"^\d+[.)]\s*", "", clean(row))
            for product in BUY_TASKS[stage]:
                if not line.startswith(product + " "):
                    continue
                price = PRICE.fullmatch(line[len(product):].strip())
                if not price:
                    return None
                cost = int(price[1])
                if (stage == "medkit_buy" and cost != MEDKIT_PRICE
                        or stage == "repair_buy" and not 0 < cost <= REPAIR_MAX_PRICE):
                    return None
                matches.append(i)
        if len(matches) == 1:
            return {"r":1,"l":matches[0]}
    if style == 0 and stage == "canister" and title == "покупка канистры":
        if (first == "да" and second == "нет" and re.fullmatch(
                r"канистра на этой заправке стоит 500\s*(?:руб(?:лей)?|₽)\.? вы хотите купить ее\??",
                clean(body))):
            return {"r":1,"i":""}
    if style == 0 and stage == "uniform" and title == "работа шахтера":
        if (first == "да" and second == "нет" and
                clean(body).rstrip("?") == "вы хотите устроиться на работу шахтера"):
            return {"r":1,"i":""}
    if (style == 0 and stage in ("deliver_ore", "quit_mine")
            and title.replace("–", "-") == "рабочий день - завершен"):
        if first == "хорошо" and not second and "рабочий день был завершен" in clean(body):
            return {"r":1,"i":""}
    if style == 0 and title == "награда" and first == "отлично":
        if (stage in ("return_final", "gift") and "награду за прохождение этапа обучения" in clean(body)
                and "кейс" in clean(body) and "бомжа" in clean(body)):
            return {"r":1,"i":""}
        if stage == "gift" and "награду за прохождение обучения" in clean(body):
            return {"r":1,"i":""}
    return None

def foreman_answer(stage, npc):
    if stage not in ("enter_mine", "uniform", "quit_mine") or not npc:
        return None
    name, body, buttons = npc
    if clean(name) != "прораб - кириллыч" or not isinstance(buttons, (list, tuple)):
        return None
    text = clean(re.sub(r"</?font\b[^>]*>", "", str(body), flags=re.I))
    if any(skip_label(x) for x in (name, body)) or any(
        not isinstance(b, dict) or skip_label(b.get("text")) for b in buttons):
        return None
    labels = [clean(b.get("text")) for b in buttons]
    keys = [b.get("key") for b in buttons]
    if any(type(key) is not int or key < 0 for key in keys) or len(set(keys)) != len(keys):
        return None
    wanted = None
    if stage in ("enter_mine", "uniform"):
        if labels == ["да"] and "устрою экскурсию" in text:
            wanted = "да"
        elif labels == ["за работу"] and ("за работу" in text or
                                           text.startswith("ладно... думаю я тебе все доходчиво объяснил")):
            wanted = "за работу"
        elif labels == ["далее"] and text.startswith((
                "во-первых, тебе нужно переодеться", "здесь тебе и предстоит попотеть",
                "после того как выкопал руду")):
            wanted = "далее"
    elif stage == "quit_mine" and len(labels) == 2 and set(labels) == {"уволиться", "остаться"}:
        if text == "уже хочешь уволиться? быстро однако":
            wanted = "уволиться"
    if wanted is not None:
        return keys[labels.index(wanted)]
    return None


def valid_point(p):
    return (isinstance(p, (list, tuple)) and len(p)==3 and
            all(type(x) in (int,float) and math.isfinite(x) for x in p))

class RouteRunner:
    """Ordered waypoint executor, requires a separately verified route.
    Never seeks the nearest waypoint or jumps directly to the destination.
    """
    def __init__(self, points):
        self.points = tuple(tuple(p) for p in points) if isinstance(points,list) and all(valid_point(p) for p in points) else ()
        self.index = 0
        self.pending = False
        self.failed = None
        if len(self.points)<2 or any(math.dist(a,b)>25 or abs(a[2]-b[2])>4
                                      for a,b in zip(self.points,self.points[1:])):
            self.failed = "Маршрут отсутствует или содержит непроверенный разрыв"
    @property
    def finished(self):
        return not self.failed and self.index==len(self.points)
    def tick(self, api, position, active, ready):
        if self.failed or self.finished or not ready or not valid_point(position):
            return None
        if active:
            return None
        point = self.points[self.index]
        dist = math.dist(position, point)
        if dist <= 1.5:
            self.index += 1
            self.pending = False
            return "Достигнута точка маршрута %s/%s" % (self.index,len(self.points))
        if self.pending or self.index == 0 or dist>27 or abs(position[2]-point[2])>5:
            self.failed = "Маршрут прерван или начат не с первой точки"
            return self.failed
        self.pending = True
        api.MoveToCoord(*point, mode="vehicle", stop_on_dialog=True, completion_distance=1.0,
                        randomization=0)
        return "Движение к точке %s/%s" % (self.index+1,len(self.points))

class StoryActions:
    kiosk_version = 4

    def __init__(self, config=None):
        self.config = config or {}
        self.stage = None
        self.sent = set()
        self.sent_by_stage = {}
        self.status = "Ожидание этапа"
        self.route = None
        self.gps = LiveGPSDriver()
        self.mine = MineController()
        self.fuel_requested = False
        self.answered_dialog = None
        self.order_file = None
        self.trace_food_request = None
        self.kiosk_delivered = None
        self.case_requested = False
        self.case_collected = False
        self.inventory_requested_at = None
        self.medkit_press = None
        self.medkit = None
        self.disconnected = False

    @classmethod
    def load(cls, *, levelup_story=False):
        try:
            config = json.loads(Path(__file__).with_name("story_action_config.json").read_text(encoding="utf-8"))
            if not isinstance(config, dict):
                return cls()
            kiosk = config.get("levelup_kiosk")
            if levelup_story and isinstance(kiosk, dict):
                for key in ("food_max_cost", "food_client_choice", "food_balance_choice"):
                    if key in kiosk:
                        config[key] = kiosk[key]
            return cls(config)
        except (OSError,ValueError):
            return cls()

    def enter(self, stage):
        if self.stage != stage:
            self.cancel_medkit_press()
            self.stage = stage
            self.sent = self.sent_by_stage.setdefault(stage, set())
            self.route = None
            self.inventory_requested_at = None
            self.shop_arrived_at = None
            self.pickup_sent_at = None
            self.status = STAGE_STATUS.get(stage, "Жду метку задания")
            if stage in ("approach", "return_first") and self.order_file is not None:
                self.order_file.unlink(missing_ok=True)

    def disconnect(self):
        self.disconnected = True
        self.cancel_medkit_press()

    def cancel_medkit_press(self):
        press = self.medkit_press
        self.medkit_press = None
        if press and self.status == press.status:
            self.status = "Аптечка · выбор отменён"

    def _once(self, key, action, label, *, dialog_hint=False):
        if key in self.sent:
            return None
        self.sent.add(key) # no repeated purchase even if outcome is uncertain
        channel = "food_hint_dialog" if dialog_hint else key
        if key == "kiosk_guide_reopened":
            channel = "kiosk_guide_close"
        observer = (getattr(self, "analysis", None) if channel in
                    ("food_hint", "food_hint_draw", "food_hint_dialog", "kiosk_guide_close") else None)
        if observer is not None:
            observer.action(channel, "start")
        try:
            if key == "food_buy" and self.order_file is not None:
                # Reserve before handing off to the game. A transport error may
                # otherwise cause a second order on the next manual login.
                try:
                    self.order_file.touch(exist_ok=False)
                except FileExistsError:
                    self.status = "Киоск · ранее уже был запрос, проверьте покупку в игре"
                    return self.status
            result = action()
            if observer is not None:
                observer.action(channel, "fail" if result is False else "ok")
            if key == "food_buy" and result is False and self.order_file is not None:
                self.order_file.unlink(missing_ok=True)
        except Exception as exc:
            if observer is not None:
                observer.action(channel, "fail")
            self.status = label+" · ошибка "+type(exc).__name__+", повтор отключён"
            return self.status
        self.status = label+(" · запрос отклонён, повтор отключён" if result is False
                           else " · запрос отправлен, жду подтверждения")
        return self.status

    def pending_dialog(self, dialog):
        # GetDialog returns the last snapshot even after a successful response.
        return active_dialog(dialog) and dialog != self.answered_dialog

    def tick_dialog(self, api, stage, dialog):
        if self.disconnected or not self.pending_dialog(dialog):
            return None
        self.enter(stage)
        choice = dialog_choice(stage, dialog, self.config.get("food_max_cost", 100))
        if choice is None:
            self.status = "Открыт другой диалог, проверьте «Диалоги»"
            return None
        key = "dialog"
        label = "Ответ в меню «" + str(dialog.get("dialog_title", ""))[:40] + "»"
        if stage == "kiosk":
            if clean(dialog.get("dialog_title")) == "еда и голод":
                key = "food_hint"
            else:
                key, label = "food_buy", "Выбор еды"
        elif "награду за прохождение этапа обучения" in clean(dialog.get("dialog_info")):
            key = "intermediate_reward"
        if key in self.sent or api.GetDialog() != dialog:
            return None
        def respond():
            result = api.SendDialogResponse(**choice)
            if result is not False:
                self.answered_dialog = dict(dialog)
            return result
        return self._once(key, respond, label, dialog_hint=(key == "food_hint"))

    def _shop_position(self, api, target, radius):
        if "shop_position" in self.sent:
            return standing_at(api, target, radius, inside=True)
        if not sync_standing(api, target, radius, inside=True):
            self.status = "24/7 · жду остановки и синхронизации в магазине"
            return False
        self.sent.add("shop_position")
        self.status = "24/7 · координаты отправлены, жду ответ игры"
        return True

    def _shop_pickup(self, api, *, leaving=False, retry=False):
        # Read the live pickup after the position update. A transfer or a
        # dialog can happen during the update, and IDs change on every visit.
        pickup = shop_pickup(api, api.getbotposition(), leaving=leaving)
        if pickup is None:
            return None
        target = SHOP_EXIT if leaving else MEDKIT_COUNTER
        if (not standing_at(api, target, 1.5, inside=True) or self.pending_dialog(api.GetDialog())):
            return None
        label = "Выход из 24/7" if leaving else "Открытие 24/7 у прилавка"
        self.pickup_sent_at = time.monotonic()
        return self._once("exit_retry" if retry else "shop", lambda: api.SendPickup(pickup),
                          f"{label} · ID {pickup}" + (" · попытка 2/2" if retry else ""))

    def tick_shop_exit(self, api, stage):
        if self.disconnected or stage not in SHOP_EXITS:
            return None
        self.enter(stage)
        retry = "shop" in self.sent
        if retry and ("exit_retry" in self.sent or self.pickup_sent_at is None
                      or time.monotonic() - self.pickup_sent_at < 1.2):
            return None
        if self._shop_position(api, SHOP_EXIT, 0.8):
            return self._shop_pickup(api, leaving=True, retry=retry)

    def tick_shop(self, api, stage, labels, position, ready):
        if self.disconnected or stage not in BUY_TASKS or not ready or not valid_point(position):
            return None
        self.enter(stage)
        if ("dialog" in self.sent or "buy_command" in self.sent or api.getbottargetposition() is not None
                or self.pending_dialog(api.GetDialog())):
            return None
        at_counter = math.dist(position, MEDKIT_COUNTER) <= 1.5
        now = time.monotonic()
        if self.pickup_sent_at is not None and now - self.pickup_sent_at < 3:
            return None
        if at_counter:
            if not self._shop_position(api, MEDKIT_COUNTER, 1.5):
                return None
            if self.shop_arrived_at is None:
                self.shop_arrived_at = now
            if "shop" not in self.sent:
                pickup_note = self._shop_pickup(api)
                if pickup_note or self.pending_dialog(api.GetDialog()):
                    return pickup_note
        # The command is visible on the counter's 3D label at 02:01 of part 1.
        counters = [l["position"] for l in labels if isinstance(l, dict)
                    and clean(l.get("text")) in ("список товаров введите /buy", "список товаров введите: /buy")
                    and valid_point(l.get("position")) and math.dist(position, l["position"]) <= 15]
        if (not counters and stage == "medkit_buy" and at_counter and api.getbotinterior() == 1
                and now - self.shop_arrived_at >= 3 and standing_at(api, MEDKIT_COUNTER, 1.5, inside=True)):
            # The recorded first shop sometimes has neither a pickup nor a sign.
            return self._once("buy_command", lambda: api.sendchat("/buy"), "Открытие магазина 24/7")
        if len(counters) != 1:
            self.status = "24/7 · ищу надпись «Список товаров» с /buy"
            return None
        x, y, z = counters[0]
        if abs(position[2] - z) > 3:
            return None
        if math.dist(position[:2], (x, y)) > 1.5:
            return self._once("counter", lambda: api.MoveToCoord(x, y, position[2], mode="walk",
                              randomization=0, stop_on_dialog=True, completion_distance=0.6),
                              "Подход к прилавку 24/7")
        if self._shop_position(api, (x, y, position[2]), 1.5):
            return self._once("buy_command", lambda: api.sendchat("/buy"), "Открытие магазина 24/7")

    def tick_inventory(self, api, stage, items, inventory_open, *, current=None, personal_window=None):
        if self.disconnected or stage not in ITEM_TASKS:
            self.cancel_medkit_press()
            return None
        self.enter(stage)
        config_key, name = ITEM_TASKS[stage]
        key = "use_" + config_key
        if key in self.sent:
            if stage == "medkit_use" and self.medkit is not None:
                self.status = self.medkit.describe()
            return None
        if not inventory_open:
            self.cancel_medkit_press()
            if "inventory_open" in self.sent:
                if (self.inventory_requested_at is not None
                        and time.monotonic() - self.inventory_requested_at >= INVENTORY_WAIT):
                    self.status = "Инвентарь · нет свежего списка предметов, повтор отключён"
                return None
            if current and not current():
                return None

            def open_once():
                result = api.open_inventory()
                if result is not False:
                    self.inventory_requested_at = time.monotonic()
                return result
            return self._once("inventory_open", open_once, "Открытие инвентаря")
        if items is None:
            self.cancel_medkit_press()
            self.status = "Инвентарь · жду актуальный список своих предметов"
            return None
        config = self.config.get(config_key)
        match = named_inventory_item(items, name, config)
        if match is None:
            self.cancel_medkit_press()
            self.status = "Нет однозначной записи предмета · " + name
            return None
        item_id, slot = match
        medkit = stage == "medkit_use"
        native = medkit and personal_window is not None and type(items[0]) is int
        action = USE_ITEM
        if medkit:
            if current and not current():
                self.cancel_medkit_press()
                return None
            press = self.medkit_press
            # StoryMenus creates a new list on each full inventory open, even
            # when the same item is still in the same slot after a reopen.
            if press is None or press.items is not items or press.match != match:
                self.medkit_press = MedkitPress(items, match)
                self.status = self.medkit_press.status
                return self.status
            if native:
                if time.monotonic() - press.started < MEDKIT_USE_DELAY:
                    return None
            else:
                action = press.select_use(api)
                if action is None:
                    changed = self.status != press.status
                    self.status = press.status
                    return self.status if changed else None
        before = read_health(api) if medkit else None
        # API reads can dispatch callbacks, including closes and inventory moves.
        if (current and not current()) or self.disconnected or self.stage != stage:
            self.cancel_medkit_press()
            return None
        if medkit and (self.medkit_press is not press or (not native and press.options(api) != press.menu)
                       or named_inventory_item(items, name, config) != match):
            self.cancel_medkit_press()
            return None
        self.medkit_press = None

        def use_once():
            if native:
                # Named delivery keeps the same reliable profile as the reference.
                result = bool(api.session.send_json(33, {"ga": item_id, "os": slot, "s": slot, "t": action},
                                                    packet_name="interface_medkit_use"))
            else:
                args = {"position": slot}
                if medkit and type(items[0]) is int:
                    args["old_position"] = slot
                result = api.inventory_action(item_id, action, **args)
            if medkit and result is not False:
                self.medkit = MedkitUse(slot, before, personal_window)
            return result
        return self._once(key, use_once, f"Использование · {name}, слот {slot}")

    def tick_food(self, api, stage, menu, *, tutorial_tea=False):
        if self.disconnected or stage != "kiosk" or not isinstance(menu, list):
            return None
        self.enter(stage)
        choice = food_choice(menu, self.config.get("food_max_cost", 100), tutorial_tea=tutorial_tea)
        if choice is None:
            self.status = "Киоск · нет подходящей еды с ID и ценой в пределах лимита"
            return None
        price, item_id, name = choice
        return self._once("food_buy", lambda: self.send_food(api, item_id),
                          f"Киоск · {name}, {price} ₽")

    def send_food(self, api, item_id):
        if self.trace_food_request is not None:
            self.trace_food_request(item_id)
        return api.setbotfood(item_id)

    def tick_kiosk(self, api, run, icons, labels, checkpoint, ready, blocked=False, current=None, draws=None):
        if self.disconnected:
            return None
        self.enter("kiosk")
        before = self.status
        generation = run.generation
        now = time.monotonic()
        dialog = api.GetDialog()
        pending_dialog = self.pending_dialog(dialog)
        hint = run.food_hint
        notice_at = run.food_notice_at
        close_key = "kiosk_guide_reopened" if run.guide_reopened else "kiosk_guide_close"
        guide_pending = run.guide_open and close_key not in self.sent
        food_guide = run.guide_id in (FOOD_GUIDE_ID, str(FOOD_GUIDE_ID))
        button = None
        if (not blocked and not pending_dialog and not run.open and not run.closed
                and not hint and notice_at is None and "food_buy" not in self.sent
                and "food_hint_draw" not in self.sent and not run.guide_close_confirmed
                and (not run.guide_open or food_guide)):
            initial = run.before_guide if run.guide_open and food_guide and run.guide_position else None
            button = hint_button(api, draws, before_guide=initial)
        if (blocked or pending_dialog or run.open or run.closed or hint or guide_pending or button is not None
                or notice_at is not None or "food_buy" in self.sent):
            run.stop(api)
        if generation != run.generation or (current and not current()):
            return None
        if "food_buy" in self.sent:
            if run.buy_at is not None and now - run.buy_at >= 10 and "запрос отправлен" in self.status:
                self.status = "Киоск · задание не сменилось, повтор покупки отключён"
        elif blocked:
            self.status = "Киоск · жду завершения диалога NPC"
        elif pending_dialog:
            self.tick_dialog(api, "kiosk", dialog)
        elif run.open or (not run.closed and notice_at is not None):
            if run.rows is not None:
                self.tick_food(api, "kiosk", run.rows, tutorial_tea=run.story)
            elif now - (run.opened_at if run.open else notice_at) < 3:
                self.status = ("Киоск · меню открыто, жду список блюд" if run.open else
                               "Киоск · игра предложила выбрать еду, жду список")
            else:
                item_id = self.config.get("food_client_choice")
                # The menu may be client-side. Require its open signal or the
                # specific in-game signal to select food after interaction.
                cap = self.config.get("food_max_cost", 100)
                ready_for_choice = run.plain or (not run.open and notice_at is not None)
                if run.balance_menu and item_id is not None:
                    item_id = self.config.get("food_balance_choice")
                    ready_for_choice = True
                required = 30 if run.balance_menu else 580
                if (ready_for_choice and not run.unsafe and type(item_id) is int and item_id > 0
                        and (cap is None or (type(cap) is int and cap >= required))):
                    self._once("food_buy", lambda: self.send_food(api, item_id),
                               f"Киоск · выбор ID {item_id}, цена не передана")
                else:
                    self.status = "Киоск · список блюд не распознан, см. «Интерфейсы»"
        elif run.closed:
            self.status = "Киоск · меню закрыто до выбора еды"
        elif hint and hint == run.food_hint and "food_hint" not in self.sent:
            hint_type, hint_id, button = hint
            self._once("food_hint", lambda: api.send_notification_response(
                notification_type=hint_type, notification_s=hint_id, button=button),
                "Киоск · подсказка «Еда и голод»")
        elif button is not None:
            self._once("food_hint_draw", lambda: api.sendClickTextdraw(button),
                       "Киоск · нижняя кнопка «Еда и голод»")
            run.next_try = now + GUIDE_MENU_WAIT
        elif guide_pending:
            if "food_hint_draw" in self.sent and now < run.next_try:
                self.status = "Киоск · жду меню после нижней кнопки"
            else:
                self._once(close_key, lambda: run.dismiss_guide(api, now),
                           f"Киоск · закрытие подсказки {KIOSK_GUIDE_INTERFACE}, ID {run.guide_id}")
        elif food_guide and (run.guide_close_sent or run.guide_close_confirmed):
            due = None
            if (ready and getattr(run, "version", None) == self.kiosk_version
                    and self.config.get("food_max_cost", 100) is None
                    and self.config.get("food_client_choice") == 8):
                due = run.client_order_at(api, now, current, self.kiosk_delivered)
            if generation != run.generation or (current and not current()):
                return None
            retry = run.retry_menu(api, now, current) if ready and due is None else None
            if due is not None and now < due:
                self.status = "Киоск · точка исчезла, доставка подтверждена, жду список блюд"
            elif due is not None:
                self._once("food_buy", lambda: self.send_food(api, 8),
                           "Киоск · точка исчезла, пробую блюдо ID 8 без списка")
            elif retry:
                self.status = retry
            elif run.menu_retried and not run.retry_accepted:
                self.status = "Киоск · движок не принял повторное нажатие"
            elif run.menu_retried and not ready:
                self.status = "Киоск · после повтора управление заблокировано"
            elif run.menu_retried:
                self.status = ("Киоск · жду меню после повторного нажатия" if now < run.next_try else
                               "Киоск · после повторного нажатия меню не пришло, покупка не отправлена")
            elif now < run.next_try:
                self.status = "Киоск · жду меню после подсказки"
            elif run.menu_packets != run.packets_before_guide:
                self.status = "Киоск · пакет меню получен, жду распознавания"
            elif not ready:
                self.status = "Киоск · жду разблокировки управления для повторного нажатия"
            elif not run.guide_position:
                self.status = "Киоск · после подсказки меню ещё не пришло, место нажатия 18 не подтверждено"
            elif run.unsafe:
                self.status = "Киоск · валюта не подтверждена, покупка отключена"
            elif run.food_hint:
                self.status = "Киоск · остаётся открытым уведомление о еде"
            else:
                self.status = "Киоск · повтор недоступен, жду меню"
        elif food_guide and run.guide_open:
            self.status = "Киоск · движок не отправил закрытие подсказки"
        elif self.sent & {"food_hint", "food_hint_draw"} and now < run.next_try:
            self.status = "Киоск · жду меню после подсказки"
        else:
            self.status = run.approach(api, icons, labels, checkpoint, ready, now, draws=draws)
        if self.sent & {"food_hint", "food_hint_draw"} and run.hint_at is None:
            run.hint_at = now
            run.next_try = max(run.next_try, now + 3)
        if "food_buy" in self.sent and run.buy_at is None:
            run.buy_at = now
        run.status = self.status
        return self.status if before != self.status else None

    def tick_styling(self, api, stage, menu, ready):
        """Apply the free black preset shown in the tutorial."""
        if self.disconnected or stage != "drive_style" or not ready:
            return None
        self.enter(stage)
        if not isinstance(menu, dict) or menu.get("open") is not True:
            return None
        if (menu.get("currency") != "RUB_GAME" or not free_option(menu)
                or clean(menu.get("title")) not in ("стайлинг центр", "стайлинг-центр")):
            self.status = "Стайлинг: неподтверждённое меню"
            return None
        colors = menu.get("colors")
        if not isinstance(colors, list):
            self.status = "Стайлинг · жду список готовых цветов"
            return None
        matches = [c for c in colors if isinstance(c, dict) and c.get("rgb") == [0, 0, 0]]
        if (len(matches) != 1 or not free_option(matches[0])
                or type(matches[0].get("id")) is not int or matches[0]["id"] < 0
                or type(matches[0].get("price")) is not int or matches[0]["price"] != 0):
            self.status = "Стайлинг: нет однозначного бесплатного чёрного цвета"
            return None
        color_id = matches[0]["id"]
        select = getattr(api, "select_story_color", None)
        buy = getattr(api, "buy_story_color", None)
        if not callable(select) or not callable(buy):
            self.status = "Стайлинг: отсутствует проверенный адаптер"
            return None
        if "style_buy" in self.sent:
            return None
        if type(menu.get("selected_id")) is not int or menu["selected_id"] != color_id:
            if isinstance(api, MenuControls) and not api.ready("color", color_id):
                self.status = "Стайлинг · нет доступной кнопки чёрного цвета"
                return None
            return self._once("style_select", lambda: select(color_id), "Выбор чёрного цвета")
        if type(menu.get("total")) is not int or menu["total"] != 0:
            self.status = "Стайлинг: стоимость не равна 0"
            return None
        if isinstance(api, MenuControls) and not api.ready("buy", color_id):
            self.status = "Стайлинг · нет доступной кнопки «Купить»"
            return None
        return self._once("style_buy", lambda: buy(color_id, 0), "Покупка чёрного цвета")

    def tick_fuel(self, api, stage, menu, ready):
        """Refueling requires a verified live adapter; no raw guessed packets."""
        if self.disconnected or stage != "refuel" or not ready:
            return None
        self.enter(stage)
        if self.fuel_requested:
            return None
        quote = fuel_quote(menu, self.config.get("fuel_max_cost", 5000))
        pay = getattr(api, "pay_story_fuel", None)
        if not callable(pay) or not isinstance(menu, dict) or menu.get("open", True) is not True:
            self.status = "АЗС · жду меню с кнопкой оплаты"
            return None
        if quote is None:
            self.status = ("АЗС · выберите объём топлива в игре" if menu.get("liters") in (None, 0) else
                           "АЗС · нет подтверждённых литров и суммы в пределах лимита")
            return None
        grade, liters, total = quote
        # A newer adapter exposes the actual current selection separately.
        # Wait for the refreshed quote before paying, rather than assuming a click succeeded.
        if "selected" in menu and menu["selected"] != grade:
            select = getattr(api, "select_story_fuel", None)
            if not callable(select):
                self.status = "АЗС: нет адаптера выбора рекомендованного топлива"
                return None
            if isinstance(api, MenuControls) and not api.ready("grade", grade):
                self.status = "АЗС · нет доступной кнопки для " + grade
                return None
            return self._once("fuel_select", lambda: select(grade),
                              "Выбор рекомендованного топлива " + grade)
        if isinstance(api, MenuControls) and (menu.get("selected") != grade or not api.ready("pay", grade)):
            self.status = "АЗС · жду выбранное топливо и кнопку «Оплатить»"
            return None
        self.fuel_requested = True
        return self._once("fuel_pay", lambda: pay(grade,liters,total),
                          "Заправка "+grade+", "+str(liters)+" л")

    def tick_reward(self, api, stage, rewards):
        if self.disconnected or stage != "gift":
            return None
        self.enter(stage)
        matches = [r["id"] for r in rewards if free_option(r) and tutorial_case(r.get("name"))
                   and type(r.get("id")) is int and r["id"] > 0]
        if len(matches) != 1 or api.get_rewards() != rewards:
            self.status = "Подарок · жду подтверждённый учебный кейс"
            return None
        return self._once("take_reward", lambda: api.take_reward(reward_id=matches[0]),
                          "Получение учебного кейса")

    def tick_case(self, api, stage, available_cases, prize_ids):
        if self.disconnected or stage != "gift":
            return None
        self.enter(stage)
        # ID must match the specific tutorial gift and be present in owned cases.
        case_id = self.config.get("tutorial_case_id")
        if self.case_requested:
            if (not self.case_collected and isinstance(prize_ids, list) and prize_ids
                    and all(type(p) is int and p > 0 for p in prize_ids)):
                self.case_collected = True
                return self._once("case_collect", lambda: api.CaseCollectReward(prize_ids),
                                  "Получение награды кейса")
            return None
        if case_id is None:
            named = [c.get("case_id") for c in available_cases if isinstance(c, dict)
                     and tutorial_case(c.get("name"))]
            case_id = named[0] if len(named) == 1 else None
        if type(case_id) is not int or case_id <= 0:
            self.status = "Кейсы · нет ID учебного кейса с подтверждённым названием"
            return None
        matches = [c for c in available_cases if isinstance(c, dict) and c.get("case_id") == case_id]
        if (len(matches) != 1 or not free_option(matches[0]) or type(matches[0]["case_id"]) is not int
                or matches[0].get("name") and not tutorial_case(matches[0]["name"])
                or type(matches[0].get("count")) is not int or matches[0]["count"] <= 0):
            self.status = "Нет однозначного бесплатного учебного кейса в списке игрока"
            return None
        if prize_ids:
            self.status = "Уже открыт экран награды, жду закрытия"
            return None

        def open_case():
            result = api.CaseOpen(case_id, skip_animation=False)
            self.case_requested = result is not False
            return result
        return self._once("case_open", open_case,
                          "Открытие принадлежащего игроку кейса")

    def tick_route(self, api, stage, position, ready, live_gps=None):
        if self.disconnected or stage not in DRIVE_TASKS:
            return None
        self.enter(stage)
        if live_gps is not None:
            note = self.gps.tick(api,stage,position,ready,live_gps)
            self.status = self.gps.status
            return note
        if self.route is None:
            routes=self.config.get("routes",{})
            route=routes.get(stage) if isinstance(routes,dict) else None
            if not isinstance(route,dict) or route.get("verified") is not True:
                self.status="Нет проверенного дорожного маршрута: "+stage
                return None
            self.route=RouteRunner(route.get("points"))
        note=self.route.tick(api,position,api.getbottargetposition() is not None,ready)
        if note or self.route.failed:
            self.status=note or self.route.failed
        return note

    def tick_mine(self, api, stage, labels, position, ready, checkpoint=None):
        """Continue the mining portion only after the actual hiring dialog.
        A server task transition, never a timer, authorizes delivery.
        """
        if self.disconnected or stage != "uniform" or "dialog" not in self.sent_by_stage.get("uniform", set()):
            return None
        get_state = getattr(api, "get_story_mine_state", None)
        state = get_state() if callable(get_state) else None
        if isinstance(state, dict) and state.get("phase") == "wait_input":
            self.status = "Раскопка руды · жду указатель, зелёную зону и кнопку мини-игры"
            return None
        if isinstance(state, dict) and state.get("phase") in ("digging", "timing", "success", "failed"):
            if api.getbottargetposition() is not None:
                api.StopMoveToCoord()
                return None
            note = self.mine.tick(api, stage, state)
            self.status = self.mine.status
            if (isinstance(api, MenuControls) and state.get("phase") == "timing"
                    and not isinstance(state.get("press"), dict)):
                self.status = "Раскопка руды · кнопка не передана движку"
            return note
        if not ready or api.getbottargetposition() is not None or not valid_point(position):
            return None
        matches = [l["position"] for l in labels if isinstance(l,dict)
                 and clean(l.get("text"))=="место добычи руды" and valid_point(l.get("position"))
                 and math.dist(position,l["position"])<=25 and abs(position[2]-l["position"][2])<=3]
        if isinstance(checkpoint, (tuple, list)):
            checkpoint = checkpoint[:3]
        if len(matches) > 1 and valid_point(checkpoint):
            matches = [p for p in matches if math.dist(p, checkpoint) <= 2]
        if len(matches) != 1:
            self.status = "Шахта: ожидание однозначной метки добычи"
            return None
        point = matches[0]
        if math.dist(position, point) <= 0.8:
            self.status = ("Шахта: ожидание интерфейса добычи" if callable(get_state)
                           else "Шахта: нет адаптера живого состояния мини-игры")
            return None
        return self._once("mine_approach", lambda: api.MoveToCoord(*point, mode="walk",
                          stop_on_dialog=True, completion_distance=0.5), "Подход к месту добычи")
