"""Stage-scoped snapshots for menus which have no dedicated PyRakBR callback."""
import time

from story_guard import task_key

TITLES = {
    "drive_style": {"стайлинг центр", "стайлинг-центр"},
    "refuel": {"заправка", "азс"},
    "uniform": {"раскопка руды"},
}


class StoryMenus:
    def __init__(self):
        self.stage = None
        self.reset()

    def reset(self):
        self.menu = self.source = None
        self.story_guide = None
        self.slava_call = None
        self.rewards = []
        self.cases = []
        self.prizes = []
        self.inventory = None

    def enter(self, stage):
        if self.stage != stage:
            self.reset()
            self.stage = stage

    def receive(self, interface, data, ids):
        closed = data.get("c") == 1 and data.get("o") != 1
        if interface == getattr(ids, "CALL_NOTIFICATION", None):
            if closed or data.get("o") == 1:
                self.slava_call = None
            if (self.stage in ("exit_shop", "drive_style", "exit_second_shop", "enter_second_car",
                               "exit_mine", "enter_return_car", "return_final")
                    and not closed and data.get("o") == 1 and task_key(data.get("h")) == "дядя слава"
                    and task_key(data.get("b")) == "ответить" and "звонок дяди славы" in task_key(data.get("s"))
                    and type(data.get("t")) is int and data["t"] >= 0):
                self.slava_call = data["t"]
        if interface == ids.INVENTORY and (closed or data.get("t") in (16, 34)):
            self.inventory = None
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
        if closed or data.get("open") is False:
            if interface == self.source:
                self.menu = self.source = None
            return
        body = data.get("menu", data)
        if not isinstance(body, dict):
            return
        title = task_key(body.get("title", data.get("title")))
        opening = data.get("o") == 1 or body.get("open") is True
        if opening or title or self.source != interface:
            if title not in TITLES[self.stage]:
                if self.source == interface:
                    self.menu = self.source = None
                return
            if not opening and self.source != interface:
                return
            if data.get("o") == 1 or self.source != interface:
                self.menu = {}
            self.source = interface
        if self.menu is None:
            return
        new = dict(self.menu)
        # Never reuse a previous total with a changed selection or quantity.
        if any(k in body for k in ("selected_id", "selected", "liters", "unit_price", "recommended")):
            new.pop("total", None)
        new.update(body, open=True)
        if title:
            new["title"] = title
        if data.get("currency", "RUB_GAME") != "RUB_GAME":
            new["currency"] = data["currency"]
        if self.stage == "refuel":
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
