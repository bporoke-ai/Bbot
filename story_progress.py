"""Observed Slava receipts and native UI fields. No local quest advancement."""
import re

from story_guard import task_key


def recommended_fuel(header):
    text = re.sub(r"\[/?color(?:=#[a-f0-9]{6})?\]", "", task_key(header))
    match = re.fullmatch(r"рекомендуемый тип топлива: (92|95|98|100)", text)
    if match:
        return int(match[1])


def mine_range(data):
    if type(data.get("g")) is not int or data["g"] != 1 or task_key(data.get("p_title")) != "раскопка руды":
        return None
    start, end, size = (data.get(key) for key in ("p_start", "p_max", "p_max_bar"))
    if all(type(x) is int for x in (start, end, size)) and 0 <= start < end <= size <= 10000:
        return start, end, size


class StoryProgress:
    """Keep only the numbers reported by the game, scoped to their tasks."""

    def __init__(self):
        self.stage = None
        self.receipts = {}
        self.gift = {}

    def enter(self, stage):
        if stage == self.stage:
            return
        self.stage = stage
        if stage in ("approach", "kiosk"):
            self.receipts.clear()
        self.gift = {"stage": "prompt"} if stage == "gift" else {}

    def game_text(self, text):
        if self.stage not in ("refuel", "leave_fuel"):
            return
        line = str(text)
        if "РЎ" in line:
            # Some builds decode this GameText as CP1251 instead of UTF-8.
            try:
                line = line.encode("cp1251").decode("utf8")
            except UnicodeError:
                return
        line = task_key(re.sub(r"~[a-z]~", " ", line))
        match = re.fullmatch(r"сумма: ([0-9]{1,6}) rub литров: ([0-9]{1,4})", line)
        if match and int(match[2]) > 0:
            self.receipts.update(fuel_cost=int(match[1]), fuel_liters=int(match[2]))

    def message(self, text):
        if self.stage == "deliver_ore":
            match = re.fullmatch(r"вы доставили руду ([0-9]{1,5}) кг", task_key(text))
            if match:
                self.receipts["ore_delivered_kg"] = int(match[1])
        elif self.stage in ("quit_mine", "exit_mine"):
            match = re.fullmatch(r"ваш рабочий день завершен\. было добыто ([0-9]{1,5}) кг\. руды "
                                 r"и заработано ([0-9]{1,8}) рублей\.", task_key(text))
            if match:
                self.receipts.update(shift_ore_kg=int(match[1]), shift_rubles=int(match[2]))

    def case_menu(self, cases):
        if self.gift.get("stage") == "prompt" and cases:
            self.gift["stage"] = "menu"

    def case_result(self, prizes):
        if self.gift.get("stage") == "menu" and prizes:
            self.gift["stage"] = "preview"

    def notification(self, text):
        if not self.gift:
            return
        line = task_key(text)
        if self.gift["stage"] == "preview" and line == "награды получены в 'добычу'":
            self.gift["stage"] = "notified"
        elif self.gift["stage"] == "notified":
            for key, pattern in (
                ("rubles", r"вы получили ([0-9]{1,10}) рублей"),
                ("level", r"получен ([0-9]{1,4}) уровень!"),
                ("xp", r"получено ([0-9]{1,10}) ед\. опыта"),
            ):
                match = re.fullmatch(pattern, line)
                if match:
                    self.gift.setdefault(key, int(match[1]))
