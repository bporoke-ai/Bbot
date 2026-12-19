"""Stage-scoped snapshots for menus which have no dedicated PyRakBR callback."""
import time
from dataclasses import dataclass, field

from story_guard import task_key
from story_styling import LINES, TutorialGarage, line_duration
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


@dataclass
class StoryPrompt:
    kind: str
    label: str
    values: tuple
    sent: bool = field(default=False, compare=False)
    due: float = field(default=0, compare=False)

    def send(self, api):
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
        self.reset()

    def reset(self):
        self.menu = self.source = None
        self.prompts = {}
        self.garage = TutorialGarage()
        self.slava_answered = False
        self.line_counts = {}
        self.rewards = []
        self.cases = []
        self.prizes = []
        self.inventory = None
        self.medkit_notice = False

    def enter(self, stage):
        if self.stage != stage:
            # The car guide is sent just BEFORE the task changes from parking
            # to boarding. The medkit guide arrives while still on medkit_buy.
            guide = self.prompts.get("guide")
            healed = self.stage == "medkit_use" and stage == "exit_shop" and self.medkit_notice
            # The fuel GUI and the quest caption can arrive in either order.
            fuel = self.menu if self.stage == "drive_fuel" and stage == "refuel" else None
            source = self.source
            self.reset()
            self.stage = stage
            self.medkit_notice = healed
            if fuel is not None:
                self.menu, self.source = dict(fuel), source
            if stage and guide is not None and not guide.sent:
                self.prompts["guide"] = guide

    @property
    def slava_call(self):
        call = self.prompts.get("call")
        return call.values[0] if call else None

    def _show(self, key, label, *values):
        # Duplicate open packets are common. A close followed by a new open,
        # a new guide ID, or the next page must each get their own response.
        prompt = StoryPrompt(key, label, values)
        if self.prompts.get(key) != prompt:
            self.prompts[key] = prompt

    def next_prompt(self, interior=None):
        for name in ("guide", "call", "line", "notice_2", "notice_1", "notice_0"):
            prompt = self.prompts.get(name)
            if prompt and not prompt.sent and time.monotonic() >= prompt.due:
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
            return
        if data.get("o") != 1:
            return
        engine = (self.stage in ("enter_first", "start_engine") and data.get("t") == 5
                  and data.get("k") == ">>" and text == "двигатель автомобиля выключен")
        info = data.get("t") == 3 and not data.get("k") and text in STORY_NOTICES
        if type(source) is int and (engine or info):
            if self.stage == "drive_style" and info and source == -1 and button == 0:
                goal = text == "цель изменена"
                self._show(key, "Закрытие подсказки · " + text, source, int(goal))
                if not self.prompts[key].due:
                    self.prompts[key].due = time.monotonic() + (3 if goal else 3.5)
            else:
                self._show(key, "Закрытие подсказки · " + text, source, button)
        else:
            self.prompts.pop(key, None)

    def _receive_prompt(self, interface, data, ids, closed):
        if not self.stage:
            return
        opening = data.get("o") == 1 and not data.get("c")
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
                else:
                    self.prompts.pop("guide", None)
        elif interface == getattr(ids, "CALL_NOTIFICATION", None):
            if not (opening or closed):
                return
            header = task_key(data.get("h"))
            caller = CALLERS.get(header)
            text = task_key(data.get("s")).replace("звонок от ", "звонок ")
            if (opening and self.stage != "kiosk" and caller and task_key(data.get("b")) == "ответить"
                    and (any(s in text for s in caller[1]) or
                         (not text and header == "дядя слава"
                          and self.stage in LINES))
                    and type(data.get("t")) is int and 0 <= data["t"] <= 255):
                if self.garage.arrived and (not self.garage.closed or self.garage.failed
                                            or header != "дядя слава" or self.slava_answered):
                    return
                self._show("call", "Ответ на звонок " + caller[0], data["t"], header)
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
                if duration and (stage == "drive_style" or self.slava_answered):
                    self._show("line", "Завершение реплики Славы", stage, index)
                    if not self.prompts["line"].due:
                        self.prompts["line"].due = time.monotonic() + duration
                elif not duration:
                    self.prompts.pop("line", None)
        elif interface == getattr(ids, "NOTIFICATION", None):
            self._notice(data, closed)

    def sent_prompt(self, prompt):
        if self.prompts.get(prompt.kind) is not prompt:
            return
        if prompt.kind == "call" and prompt.values[1] == "дядя слава":
            self.slava_answered = True
        elif prompt.kind == "line":
            stage, index = prompt.values
            self.line_counts[stage] = index + 1

    def _inventory(self, data):
        # A partial change is not a fresh list. Never use a pre-move slot or
        # open /inv over a trade window. Only a new personal snapshot unlocks use.
        action = data.get("t")
        if data.get("c") == 1 or data.get("open") is False or action in (16, 34):
            self.inventory_open = False
            self.inventory = None
        elif action == 17 or type(data.get("i", 0)) is not int or data.get("i", 0) != 0:
            self.inventory_open = True
            self.inventory = None
        elif data.get("o") == 1:
            self.inventory_open = True
            rows = data.get("it")
            self.inventory = (list(rows) if isinstance(rows, list)
                              and self.stage in ("medkit_use", "canister_use", "repair_use") else None)
        elif "it" in data or (action is not None and action not in (20, 33)):
            self.inventory = None

    def receive(self, interface, data, ids):
        closed = data.get("c") == 1 and data.get("o") != 1
        if self.stage == "drive_style" and interface == 28:
            if self.garage.arrived and not self.garage.closed:
                self.slava_answered = False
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
                                   price=row.get("price", 0), paid=row.get("paid", False))
                              for row in data["cc"] if isinstance(row, dict)]
                self.prizes = []
        if self.stage not in TITLES or interface in (ids.REWARD, ids.CASES, ids.INVENTORY, ids.SHOP_FOOD):
            return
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
