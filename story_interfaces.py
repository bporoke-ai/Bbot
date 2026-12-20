"""Stage-scoped snapshots for menus which have no dedicated PyRakBR callback."""
import time
import math
from dataclasses import dataclass, field

from story_guard import free_option, task_key
from story_gps import point
from story_progress import StoryProgress, mine_range, recommended_fuel
from story_routes import routes
from story_styling import CALL_STAGES, TutorialGarage, line_duration
from story_transport import ENGINE_STAGES, engine_button
from story_kiosk import FOOD_GUIDE_ID, GUIDE_ID, KIOSK_GUIDE_INTERFACE, close_tutorial_guide

FUEL_STAGES = {"drive_fuel", "refuel"}
TITLES = {
    "drive_style": {"стайлинг центр", "стайлинг-центр"},
    **{stage: {"заправка", "азс"} for stage in FUEL_STAGES},
    "uniform": {"раскопка руды"},
}

CALLERS = {
    "дядя слава": ("Дяди Славы", ("звонок дяди славы",)),
    "дядя михалыч": ("Дяди Михалыча", ("звонок дяди михалыча", "звонок михалыча")),
    "михалыч": ("Михалыча", ("звонок дяди михалыча", "звонок михалыча")),
}
MEDKIT_NOTICE = "вы использовали аптечку. здоровье пополнено на 60 единиц"
STORY_NOTICES = {"цель изменена", "прогресс сохранен", MEDKIT_NOTICE}
GUIDE_DELAYS = {
    ("medkit_buy", "22"): 2.9, ("medkit_use", "22"): 2.9,
    ("drive_fuel", "2"): 3, ("refuel", "2"): 3,
    ("repair_buy", "24"): 3, ("exit_second_shop", "24"): 3,
}
WORK_LOCATIONS = {
    "repair_buy": ("repair_buy.walk", 3),
    "canister": ("canister.walk", 6),
    "uniform": ("uniform.walk", 5),
    "deliver_ore": ("deliver_ore.walk", 5),
    "quit_mine": ("deliver_ore.walk", 5),
}


@dataclass
class StoryPrompt:
    kind: str
    label: str
    values: tuple
    sent: bool = field(default=False, compare=False)
    due: float = field(default=0, compare=False)
    expires: float | None = field(default=None, compare=False)
    line_text: str = ""

    def send(self, api):
        if self.kind == "engine":
            kind, source, button = self.values
            if source is None:
                return api.send_call_notification_response(notification_type=kind, button=button)
            return api.send_notification_response(c=13, notification_type=kind, notification_s=source, button=button)
        if self.kind == "line":
            return api.session.send_json(114, {"c": 1}, packet_name="interface_npc_dialog_response")
        if self.kind.startswith("notice_") and self.values[0] == -1 and self.due:
            return api.session.send_json(13, {"b": self.values[1], "s": -1, "t": 1},
                                         packet_name="interface_notification_response")
        if self.kind == "guide":
            return close_tutorial_guide(api)
        if self.kind == "call":
            return api.send_call_notification_response(notification_type=self.values[0], button=1)
        source, button = self.values
        return api.send_notification_response(c=13, notification_type=1, notification_s=source, button=button)


class StoryMenus:
    def __init__(self):
        self.stage = None
        self.inventory_open = False
        self.personal_window = None
        self.progress = StoryProgress()
        self.reset()

    def reset(self):
        self.menu = self.source = None
        self.dialog = None
        self.prompts = {}
        self.garage = TutorialGarage()
        self.slava_answered = False
        self.calls_attempted = set()
        self.outgoing_call = None
        self.hidden_at = None
        self.npc_replies = set()
        self.line_counts = {}
        self.spoken_lines = set()
        self.rewards = []
        self.cases = []
        self.prizes = []
        self.inventory = None
        self.medkit_notice = False
        self.shop_progress = False

    def enter(self, stage):
        self.hidden_at = None
        self.progress.enter(stage)
        if self.stage != stage:
            # The car guide is sent just BEFORE the task changes from parking
            # to boarding. The medkit guide arrives while still on medkit_buy.
            guide = self.prompts.get("guide")
            boarding = (self.stage, stage) == ("parking", "enter_first")
            healed = self.stage == "medkit_use" and stage == "exit_shop" and self.medkit_notice
            if (self.stage, stage) != ("medkit_use", "exit_shop"):
                self.personal_window = None
            # The fuel GUI and the quest caption can arrive in either order.
            fuel = self.menu if self.stage == "drive_fuel" and stage == "refuel" else None
            source = self.source
            self.reset()
            self.stage = stage
            self.medkit_notice = healed
            if fuel is not None:
                self.menu, self.source = dict(fuel), source
            if guide is not None and not guide.sent and (boarding or (stage, guide.values[0]) in GUIDE_DELAYS):
                self.prompts["guide"] = guide

    def hide(self):
        if self.hidden_at is None:
            self.hidden_at = time.monotonic()

    def shown(self, dialog_id, style, title, info, button1, button2):
        self.dialog = dict(dialog_id=dialog_id, dialog_style=style, dialog_title=title,
                           dialog_info=info, dialog_button1=button1, dialog_button2=button2)

    def dialog_ready(self, api, dialog):
        """GetDialog caches a menu even across visits to the same 24/7."""
        if self.stage not in WORK_LOCATIONS:
            return True
        if (not self.can_reply() or self.dialog is None or not isinstance(dialog, dict)
                or any(dialog.get(key) != val for key, val in self.dialog.items())
                or api.getbotsyncstate() != "onfoot"):
            return False
        route, radius = WORK_LOCATIONS[self.stage]
        pos, interior = point(api.getbotposition()), api.getbotinterior()
        return (type(interior) is int and interior >= 0 and (interior == 0) == (self.stage == "canister")
                and pos is not None and math.dist(pos, routes()[route]["points"][-1]) <= radius)

    def can_reply(self):
        # The quest HUD disappears just before the tour, farewell and calls.
        return self.stage is not None and (self.hidden_at is None or time.monotonic() - self.hidden_at <= 30)

    @property
    def waiting_guide(self):
        guide = self.prompts.get("guide")
        return guide is not None and not guide.sent

    @property
    def slava_call(self):
        call = self.prompts.get("call")
        if call and not call.sent and self.can_reply() and time.monotonic() <= call.expires:
            return call.values[0]

    def _show(self, key, label, *values, line_text=""):
        # Duplicate open packets are common. A close followed by a new open,
        # a new guide ID, or the next page must each get their own response.
        prompt = StoryPrompt(key, label, values, line_text=line_text)
        if self.prompts.get(key) != prompt:
            self.prompts[key] = prompt

    def reserve_prompt(self, prompt):
        """Reserve one attempt before sending, even on a transport error."""
        prompt.sent = True
        if prompt.kind == "call":
            self.outgoing_call = prompt
            self.calls_attempted.add(prompt.values[1])

    def next_prompt(self, interior=None, *, allow_engine=False):
        now = time.monotonic()
        for name in ("guide", "call", "engine", "line", "notice_goal", "notice_progress",
                     "notice_2", "notice_1", "notice_0"):
            prompt = self.prompts.get(name)
            if prompt and not prompt.sent and now >= prompt.due:
                if name == "engine" and not allow_engine:
                    continue
                if name == "line" and prompt.values[0] != "drive_style" and not self.slava_answered:
                    continue
                if name in ("engine", "call", "line") and not self.can_reply():
                    continue
                if prompt.expires is not None and now > prompt.expires:
                    continue
                if name == "call" and self.stage in ("exit_shop", "exit_mine") and interior not in (None, 0):
                    continue
                if name == "call" and self.garage.arrived:
                    if not self.garage.closed or self.garage.failed or interior != 0:
                        continue
                return prompt
        return None

    def _notice(self, data, closed):
        # Several banners can coexist. Acknowledge only the known FTUE text,
        # never the affirmative button on a purchase or skip-quest offer.
        button, source = data.get("b"), data.get("s")
        text = task_key(data.get("i")).rstrip(".")
        if data.get("o") == 1 and not data.get("c") and not data.get("k"):
            self.progress.notification(data.get("i"))
        if (self.stage in ("medkit_use", "exit_shop") and data.get("o") == 1
                and not data.get("c") and data.get("t") == 3 and not data.get("k")
                and text == MEDKIT_NOTICE):
            self.medkit_notice = True
        if closed and button is None:
            for key in list(self.prompts):
                if key.startswith("notice_"):
                    self.prompts.pop(key)
            return
        if type(button) is not int or button not in (0, 1, 2):
            return
        key = f"notice_{button}"
        if closed:
            self.prompts.pop(key, None)
            if button == 0:
                self.prompts.pop("notice_goal", None)
                self.prompts.pop("notice_progress", None)
            return
        if data.get("o") != 1 or data.get("c"):
            return
        engine = (self.stage in ("enter_first", "start_engine") and data.get("t") == 5
                  and data.get("k") == ">>" and text == "двигатель автомобиля выключен")
        info = data.get("t") == 3 and not data.get("k") and text in STORY_NOTICES
        if type(source) is int and (engine or info):
            if self.stage == "drive_style" and info and text != MEDKIT_NOTICE and source == -1 and button == 0:
                goal = text == "цель изменена"
                key = "notice_goal" if goal else "notice_progress"
                self._show(key, "Закрытие подсказки · " + text, source, int(goal))
                if not self.prompts[key].due:
                    self.prompts[key].due = time.monotonic() + (3 if goal else 3.5)
            else:
                self._show(key, "Закрытие подсказки · " + text, source, button)
                if (self.stage == "drive_shop" and self.shop_progress and text == "прогресс сохранен"
                        and source == -1 and not self.prompts[key].due):
                    self.prompts[key].due = time.monotonic() + 1.9
        else:
            self.prompts.pop(key, None)

    def _receive_prompt(self, interface, data, ids, closed):
        if not self.stage:
            return
        opening = data.get("o") == 1 and not data.get("c")
        if self.stage in ENGINE_STAGES and interface in (getattr(ids, "CALL_NOTIFICATION", None),
                                                        getattr(ids, "NOTIFICATION", None)):
            ordinary = interface == getattr(ids, "NOTIFICATION", None)
            action = engine_button(data, ordinary=ordinary)
            previous = self.prompts.get("engine")
            if action and self.can_reply():
                self._show("engine", "Запуск двигателя", *action)
                if self.prompts["engine"].expires is None:
                    self.prompts["engine"].expires = time.monotonic() + 10
            elif previous and (previous.values[1] is not None) == ordinary:
                self.prompts.pop("engine")
        if interface == KIOSK_GUIDE_INTERFACE:
            if closed:
                live = self.prompts.get("guide")
                if live and ("id" not in data or str(data["id"]) == live.values[0]):
                    self.prompts.pop("guide")
            elif opening:
                key, page = data.get("id"), data.get("page", 0)
                # The kiosk tracks its own close and food-menu retries.
                if self.stage == "kiosk" and str(key) == str(FOOD_GUIDE_ID):
                    self.prompts.pop("guide", None)
                    return
                if ((type(key) is int and 0 <= key < 2**31 or isinstance(key, str) and GUIDE_ID.fullmatch(key))
                        and type(page) is int and page >= 0):
                    self._show("guide", f"Закрытие подсказки {key}", str(key), page)
                    delay = GUIDE_DELAYS.get((self.stage, str(key)))
                    if delay and not self.prompts["guide"].due:
                        self.prompts["guide"].due = time.monotonic() + delay
                else:
                    self.prompts.pop("guide", None)
        elif interface == getattr(ids, "CALL_NOTIFICATION", None):
            header = task_key(data.get("h"))
            caller = CALLERS.get(header)
            text = task_key(data.get("s")).replace("звонок от ", "звонок ").rstrip(".")
            if (opening and self.can_reply() and self.stage in CALL_STAGES and caller
                    and header not in self.calls_attempted and task_key(data.get("b")) == "ответить"
                    and (any(text == "нажмите 'ответить' для ответа на " + s for s in caller[1])
                         or not text and header == "дядя слава")
                    and type(data.get("t")) is int and 0 <= data["t"] <= 255):
                if self.garage.arrived and (not self.garage.closed or self.garage.failed
                                            or header != "дядя слава" or self.slava_answered):
                    self.prompts.pop("call", None)
                    return
                self._show("call", "Ответ на звонок " + caller[0], data["t"], header)
                if self.prompts["call"].expires is None:
                    self.prompts["call"].expires = time.monotonic() + 10
                if self.garage.closed and not self.prompts["call"].due:
                    self.prompts["call"].due = time.monotonic() + 1
            else:
                self.prompts.pop("call", None)
        elif interface == getattr(ids, "DIALOG_NPC", None):
            if closed:
                self.prompts.pop("line", None)
            elif opening:
                stage = "after_paint" if self.garage.closed else self.stage
                index = self.line_counts.get(stage, 0)
                duration = line_duration(stage, index, data)
                answering = self.outgoing_call and self.outgoing_call.values[1] == "дядя слава"
                if (duration and (stage == "drive_style" or self.slava_answered or answering)
                        and task_key(data.get("t")) not in self.spoken_lines):
                    self._show("line", "Завершение реплики Славы", stage, index, line_text=task_key(data.get("t")))
                    if not self.prompts["line"].due:
                        self.prompts["line"].due = time.monotonic() + duration
                else:
                    self.prompts.pop("line", None)
        elif interface == getattr(ids, "NOTIFICATION", None):
            self._notice(data, closed)

    def sent_prompt(self, prompt):
        # A close may arrive synchronously during the response. It must not
        # discard the next voiced line. An actual quest change resets both.
        if self.prompts.get(prompt.kind) is not prompt and self.outgoing_call is not prompt:
            return
        if prompt.kind == "call":
            self.outgoing_call = None
            self.calls_attempted.add(prompt.values[1])
            if prompt.values[1] == "дядя слава":
                self.slava_answered = True
        elif prompt.kind == "line":
            stage, index = prompt.values
            self.line_counts[stage] = index + 1
            self.spoken_lines.add(prompt.line_text)

    def _inventory(self, data):
        # A partial change is not a fresh list. Never use a pre-move slot or
        # open /inv over a trade window. Only a new personal snapshot unlocks use.
        action = data.get("t")
        if data.get("c") == 1 or data.get("open") is False or data.get("o") == 0 or action in (16, 34):
            self.inventory_open = False
            self.personal_window = None
            self.inventory = None
        elif action == 17 or type(data.get("i", 0)) is not int or data.get("i", 0) != 0:
            self.inventory_open = True
            self.personal_window = None
            self.inventory = None
        elif data.get("o") == 1:
            self.inventory_open = True
            # Keep this identity across t=19 and the quest change, but never
            # close a trade or a different inventory opened after treatment.
            if self.personal_window is None:
                self.personal_window = object()
            rows = data.get("it")
            self.inventory = (list(rows) if isinstance(rows, list)
                              and self.stage in ("medkit_use", "canister_use", "repair_use") else None)
        elif "it" in data or (action is not None and action not in (20, 33)):
            self.inventory = None

    def receive(self, interface, data, ids):
        closed = data.get("c") == 1 and data.get("o") != 1 or data.get("o") == 0
        if interface == getattr(ids, "DIALOG_MENU", None) and closed:
            self.dialog = None
        if self.stage == "drive_style" and interface == 28:
            if self.garage.arrived and not self.garage.closed:
                self.slava_answered = False
                self.outgoing_call = None
                self.calls_attempted.clear()
                self.prompts.pop("call", None)
                self.prompts.pop("line", None)
            self.garage.palette(data, time.monotonic())
            return
        self._receive_prompt(interface, data, ids, closed)
        if interface == ids.INVENTORY:
            self._inventory(data)
        elif interface == ids.REWARD and closed:
            self.rewards = []
        elif interface == ids.CASES and self.stage == "gift":
            if closed:
                self.cases, self.prizes = [], []
            elif data.get("t") == 1 and isinstance(data.get("cc"), list):
                # The engine's CaseMenuOpen callback retains only id and count.
                # Preserve the title and any price from this exact ownership list.
                self.cases = [dict(case_id=row.get("id"), count=row.get("cot"),
                                   name=row.get("name", row.get("n", row.get("title"))),
                                   disabled=not free_option(data) or not free_option(row))
                              for row in data["cc"] if isinstance(row, dict)]
                self.progress.case_menu(self.cases)
                self.prizes = []
            elif data.get("t") == 2:
                prizes = data.get("pr")
                self.prizes = (list(prizes) if isinstance(prizes, list)
                               and all(type(p) is int and p > 0 for p in prizes) else [])
                self.progress.case_result(self.prizes)
        if self.stage not in TITLES or interface in (ids.REWARD, ids.CASES, ids.INVENTORY, ids.SHOP_FOOD):
            return
        if not closed and data.get("o") == 1 and not data.get("c"):
            data = self._native_menu(interface, data)
        body = data.get("menu", data)
        if (closed or data.get("open") is False or not isinstance(body, dict)
                or body.get("open") is False or body.get("c") == 1):
            if interface == self.source:
                self.menu = self.source = None
            return
        title = task_key(body.get("title", data.get("title")))
        opening = data.get("o") == 1 or data.get("open") is True or body.get("open") is True
        if opening or title or self.source != interface:
            if title not in TITLES[self.stage]:
                if self.source == interface:
                    self.menu = self.source = None
                return
            if not opening and self.source != interface:
                return
            if opening or self.source != interface:
                self.menu = {}
            self.source = interface
        if self.menu is None:
            return
        new = dict(self.menu)
        # Never reuse a previous total with a changed selection or quantity.
        if "currency" in data or any(k in body for k in (
                "selected_id", "selected", "liters", "unit_price", "recommended", "currency")):
            new.pop("total", None)
        new.update(body, open=True)
        if title:
            new["title"] = title
        if "currency" in data and ("currency" not in body or data["currency"] != "RUB_GAME"):
            new["currency"] = data["currency"]
        if self.stage in FUEL_STAGES:
            if data.get("premium") or data.get("donate") or data.get("disabled"):
                new["disabled"] = True
            for key in ("recommended", "selected"):
                value = new.get(key)
                if str(value) in ("92", "95", "98", "100"):
                    new[key] = "АИ-" + str(value)
        if self.stage == "uniform":
            # Never refresh the timestamp of an earlier pointer on an unrelated update.
            if body.get("phase") == "timing" and not all(
                    k in body for k in ("pointer", "green_start", "green_end", "round_id", "press")):
                new["phase"] = None
            if body.get("phase") in ("digging", "timing", "success", "failed"):
                new["sampled_at"] = time.monotonic()
            elif "progress" in body:
                new["phase"] = "digging"
        self.menu = new

    def _native_menu(self, interface, data):
        """A recommendation or a progress interval alone cannot authorize input."""
        if interface == 2 and self.stage in FUEL_STAGES:
            octane = recommended_fuel(data.get("h"))
            if octane:
                self.progress.receipts["recommended_octane"] = octane
                return {"title": "АЗС", "recommended": octane, **data}
        if interface == 31 and self.stage == "uniform":
            interval = mine_range(data)
            if interval:
                self.progress.receipts["mine_range"] = interval
                return {"title": "Раскопка руды", "phase": "digging", **data}
            if data.get("g") == 2 and self.source == 31 and self.menu and self.menu.get("g") in (1, 2):
                return {"title": "Раскопка руды", "phase": "wait_input", **data}
        return data

    def controls(self, api, menu, draws):
        return MenuControls(api, menu, draws, lambda: self.menu is menu)


class MenuControls:
    """Use a native adapter when present, otherwise only explicitly linked live TextDraws."""
    def __init__(self, api, menu, textdraws, current):
        self.current = current
        self.api = api
        self.menu = menu
        self.textdraws = textdraws

    def __getattr__(self, name):
        return getattr(self.api, name)

    def _button(self, control, labels):
        if not self.current() or not isinstance(control, dict):
            return None
        key = control.get("textdraw_id")
        if type(key) is not int or key < 0:
            return None
        text, offered = self.textdraws.get(key, ("", False))
        if not offered or task_key(text) not in labels:
            return None
        live = self.api.gettextdraw(key)
        if not live or not live.get("selectable") or task_key(live.get("text")) != task_key(text):
            return None
        return key

    def _click(self, control, labels):
        key = self._button(control, labels)
        if key is None or not self.current():
            return False
        return self.api.sendClickTextdraw(key) is not False

    def _color(self, color_id):
        rows = [r for r in self.menu.get("colors", []) if isinstance(r, dict) and r.get("id") == color_id]
        return rows[0] if len(rows) == 1 else None

    def _grade(self, grade):
        grades = self.menu.get("grades")
        return grades.get(grade) if isinstance(grades, dict) else None

    def ready(self, action, choice):
        if action == "color":
            return self._button(self._color(choice), {"черный", "черный цвет", "#000000"}) is not None
        if action == "grade":
            return self._button(self._grade(choice), {task_key(choice)}) is not None
        if action in ("buy", "pay"):
            return self._button(self.menu.get(action), {"купить" if action == "buy" else "оплатить"}) is not None
        return False

    def select_story_color(self, color_id):
        return self._click(self._color(color_id), {"черный", "черный цвет", "#000000"})

    def buy_story_color(self, color_id, total):
        return self._click(self.menu.get("buy"), {"купить"})

    def select_story_fuel(self, grade):
        return self._click(self._grade(grade), {task_key(grade)})

    def pay_story_fuel(self, grade, liters, total):
        return self._click(self.menu.get("pay"), {"оплатить"})

    def get_story_mine_state(self):
        return self.menu if self.current() else None

    def press_story_mine_timing(self, round_id):
        if (not self.current() or self.menu.get("round_id") != round_id
                or not 0 <= time.monotonic() - self.menu["sampled_at"] <= 0.12):
            return "mine_not_sent"
        if not self._click(self.menu.get("press"), {"нажать", "ударить", "копать"}):
            return "mine_not_sent"
        return True
