"""Quest-scoped decisions and observations for the Uncle Slava story."""
import math
import re

from story_dialogs import choose
from story_live import norm
from story_paths import POINTS
from story_route import valid_position
from tutorial import TUTORIAL_HINT_INTERFACE


CANISTER = "купить канистру с бензином"
REPAIR = "купить ремонтный набор"
UNIFORM = "переодеться в рабочую форму"
BELT = ("сдайте руду на ленту", "сдайте руду на пункт", "сдать руду на пункт")
FUEL = "заправить автомобиль"


def near(pos, target, distance):
    return valid_position(pos) and math.dist(pos, target) <= distance


def cashier(api):
    """Only respond to the sign at the tutorial cashier, never arbitrary chat."""
    pos = api.getbotposition()
    if not near(pos, POINTS["repair"][1], 2):
        return False
    labels = api.getall3dtextlabels()
    if not isinstance(labels, dict):
        return False
    for label in labels.values():
        if not isinstance(label, dict) or norm(label.get("text")) != "список товаров введите /buy":
            continue
        point = tuple(label.get(k) for k in ("x", "y", "z"))
        if near(point, pos, 2.5) and near(point, POINTS["repair"][1], 1.5):
            return True
    return False


class TutorialWork:
    def __init__(self):
        self.task = ""
        self.open_requested = False
        self.dialog = None
        self.report = {}
        self.hint_due = None
        self.hint_attempted = False
        self.waiting = None

    def quest(self, text):
        task = norm(text).replace("'", "").replace('"', "").replace("«", "").replace("»", "")
        if task == self.task:
            return
        if task == "отъехать от заправки" and self.task == FUEL:
            self.report["fuel_next_task"] = True
        if task == "войти в магазин 24/7" and self.task == CANISTER:
            self.report["canister_next_task"] = True
        if task in ("выйти из магазина 24/7", "выйти из магазина") and self.task == REPAIR:
            self.report["repair_next_task"] = True
        if task in BELT and self.task == UNIFORM:
            self.report["ore_task_seen"] = True
        self.task = task
        self.open_requested = False
        self.dialog = None
        self.hint_due = None
        self.hint_attempted = False
        self.waiting = None

    def shown(self, dialog_id, style, title, info, button1, button2):
        self.dialog = dict(dialog_id=dialog_id, dialog_style=style, dialog_title=title,
                           dialog_info=info, dialog_button1=button1, dialog_button2=button2)

    def fresh(self, dialog):
        return (self.dialog is not None and isinstance(dialog, dict)
                and all(dialog.get(k) == v for k, v in self.dialog.items()))

    def request_menu(self, api, frozen):
        if (self.task != REPAIR or self.open_requested or self.dialog is not None or frozen is not False
                or api.getbotinterior() != 1 or api.getbotsyncstate() != "onfoot"
                or api.getbottargetposition() is not None or not api.is_connected() or not cashier(api)):
            return False
        self.open_requested = True
        api.sendchat("/buy")
        return True

    def dialog_action(self, api, task, dialog, answered, context):
        # The task panel disappears just before the end-of-shift dialog.
        if not task and norm(context) in BELT:
            task = context
        action = choose(task, dialog, answered=answered)
        if not action or action.kind == "shop_medkit":
            return action
        if not self.fresh(dialog) or api.getbotsyncstate() != "onfoot":
            return None
        pos = api.getbotposition()
        interior = api.getbotinterior()
        if action.kind == "shop_repair":
            if interior != 1 or not near(pos, POINTS["repair"][1], 3):
                return None
        elif action.kind == "fuel_canister":
            if interior != 0 or not near(pos, POINTS["canister"][-1], 6):
                return None
        elif action.kind in ("mine_job", "mine_end"):
            key = "locker" if action.kind == "mine_job" else "belt"
            if not interior or not near(pos, POINTS[key][-1], 5):
                return None
        return action

    def ui(self, interface, data, now=0):
        if interface == TUTORIAL_HINT_INTERFACE:
            hint = {"ехать на заправку": 2, "выйти из магазина 24/7": 24}.get(self.task)
            if (type(data.get("id")) is int and data["id"] == hint and data.get("o") == 1
                    and not self.hint_attempted and data.get("c") != 1):
                if self.hint_due is None:
                    self.hint_due = now + 3
            else:
                self.hint_due = None
        if interface == 2 and self.task == FUEL and data.get("o") == 1:
            heading = re.sub(r"\[/?color(?:=#[a-f0-9]{6})?\]", "", norm(data.get("h")))
            match = re.fullmatch(r"рекомендуемый тип топлива: (92|95|98|100)", heading)
            if match:
                self.report["recommended_octane"] = int(match[1])
                self.waiting = "fuel_wait_input"
        if (interface == 31 and self.task == UNIFORM and data.get("o") == 1 and data.get("g") == 1
                and norm(data.get("p_title")) == "раскопка руды"):
            start, end, size = (data.get(k) for k in ("p_start", "p_max", "p_max_bar"))
            if all(type(x) is int for x in (start, end, size)) and 0 <= start < end <= size <= 10000:
                self.report.update(mine_start=start, mine_target=end, mine_scale=size)
                self.waiting = "mine_progress"
        if (interface == 31 and self.task == UNIFORM and self.waiting == "mine_progress"
                and data.get("o") == 1 and data.get("g") == 2):
            self.waiting = "mine_wait_input"

    def hint_tick(self, session, now):
        if self.hint_due is None:
            return None
        if now < self.hint_due:
            return "story_hint_wait"
        self.hint_due = None
        self.hint_attempted = True
        if session.send_json(TUTORIAL_HINT_INTERFACE, {"c": 1}, packet_name="interface_tutorial_hint_close"):
            return "story_hint_closed"
        return "story_hint_failed"

    def game_text(self, text):
        if self.task not in (FUEL, "отъехать от заправки"):
            return
        line = str(text)
        if "РЎ" in line:
            try:
                line = line.encode("cp1251").decode("utf8")
            except UnicodeError:
                return
        line = norm(re.sub(r"~[a-z]~", " ", line))
        match = re.fullmatch(r"сумма: ([0-9]{1,6}) rub литров: ([0-9]{1,4})", line)
        if match and int(match[2]) > 0:
            self.report.update(fuel_cost=int(match[1]), fuel_liters=int(match[2]))

    def message(self, text):
        if self.task in BELT:
            match = re.fullmatch(r"вы доставили руду ([0-9]{1,5}) кг", norm(text))
            if match:
                self.report["ore_delivered_kg"] = int(match[1])
        if self.task in ("уволиться с работы и сдать форму", "выйти из шахты"):
            match = re.fullmatch(r"ваш рабочий день завершен\. было добыто ([0-9]{1,5}) кг\. руды "
                                 r"и заработано ([0-9]{1,8}) рублей\.", norm(text))
            if match:
                self.report.update(shift_ore_kg=int(match[1]), shift_rubles=int(match[2]))
