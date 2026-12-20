"""Video-backed milestone monitor. Not a route executor.
A new run requires the first task. An explicit existing-account launch may
start on a fresh kiosk task. A missing milestone stops
automatic tutorial actions; a hidden quest HUD never implies completion.
"""
import json
from pathlib import Path
from tutorial import normalize

MILESTONES = tuple(json.loads(Path(__file__).with_name("story_video_stages.json").read_text(encoding="utf-8")))

def task_key(text):
    return normalize(text).replace("ё", "е").translate(str.maketrans("’“”„", "''''"))


def free_option(row):
    """Reject any explicit cost, conflicting currency or unavailable control."""
    return (isinstance(row, dict) and row.get("currency", "RUB_GAME") == "RUB_GAME"
            and not any(row.get(k) for k in ("paid", "premium", "donate", "disabled"))
            and row.get("available", True) and row.get("enabled", True)
            and all(str(row[k]).strip() in ("0", "0.0") for k in ("price", "cost", "total") if k in row))


def quest_key(text, anchor=None):
    """Resolve recurring captions at their actual visit, before checking order."""
    key = task_key(text).replace("–", "-").replace("—", "-")
    if key in ("сесть в ласточку дяди славы", "сесть в 'ласточку дяди славы'"):
        return "сесть в 'ласточку' дяди славы"
    if key == "сядьте в автомобиль":
        return "сесть в автомобиль"
    if key in ("сдать руду на пункт", "сдайте руду на пункт"):
        return "сдайте руду на ленту"
    if key in ("отправиться в стайлинг центр", "отправьтесь в стайлинг центр",
               "отправьтесь в стайлинг-центр"):
        return "отправиться в стайлинг-центр"
    shop = key.replace("'24/7'", "24/7")
    if shop in ("отправиться в магазин 24/7", "отправьтесь в магазин 24/7"):
        return "отправиться в магазин '24/7'"
    if shop in ("войти в магазин 24/7", "войдите в магазин 24/7"):
        # The first door sometimes gets a separate caption while parking.
        return "отправиться в магазин '24/7'" if anchor == "drive_shop" else "войти в магазин '24/7'"
    if shop in ("выйти из магазина 24/7", "выйти из магазина"):
        if anchor in ("repair_buy", "exit_second_shop"):
            return "выйти из магазина '24/7'"
        if anchor in ("medkit_use", "exit_shop"):
            return "выйти из магазина"
    return key

OPTIONAL_TASKS = {
    "start_engine": ({"enter_first"}, (
        "Заведите двигатель автомобиля", "Заведите двигатель", "Завести двигатель автомобиля",
        "Завести двигатель", "Запустить двигатель автомобиля", "Запустить двигатель",
        "Запустите двигатель автомобиля", "Запустите двигатель", "Завести мотор", "Завести автомобиль",
    )),
    # This same caption is also used after the second shop and after the mine.
    "enter_style_car": ({"exit_shop"}, ("Сесть в автомобиль",)),
    "canister_use": ({"canister", "enter_shop"}, ("Использовать канистру с бензином", "Заправить автомобиль из канистры")),
    "repair_use": ({"repair_buy", "exit_second_shop", "enter_second_car"}, ("Использовать ремонтный набор", "Починить автомобиль ремонтным набором")),
}

class StoryGuard:
    def __init__(self, *, allow_kiosk_start=False):
        self.allow_kiosk_start = allow_kiosk_start
        self.index = -1
        self.blocked = None
        self.last_task = ""
        self.last_caption = ""
        self.unmapped = None
        self.optional_stage = None
        self.first_door = False

    def observe(self, text):
        anchor = MILESTONES[self.index]["id"] if self.index >= 0 else None
        key = quest_key(text, anchor)
        if not key or self.blocked:
            return
        first_event = not self.last_task
        self.last_task = key
        self.last_caption = str(text)
        if self.index == -1:
            if self.allow_kiosk_start and first_event and key == task_key(MILESTONES[1]["task"]):
                self.index = 1
                self.unmapped = None
                return
            if key == task_key(MILESTONES[0]["task"]):
                self.index = 0
                self.unmapped = None
            else:
                self.unmapped = key
            return
        self.optional_stage = None
        if anchor == "drive_shop" and quest_key(text) == "войти в магазин '24/7'":
            self.first_door = True
        for stage, (anchors, texts) in OPTIONAL_TASKS.items():
            if anchor in anchors and any(key == task_key(text) for text in texts):
                self.optional_stage = stage
                self.unmapped = None
                return
        if key == task_key(MILESTONES[self.index]["task"]):
            self.unmapped = None
            return
        next_index = self.index + 1
        if next_index < len(MILESTONES) and key == task_key(MILESTONES[next_index]["task"]):
            self.index = next_index
            self.unmapped = None
            return
        if any(key == task_key(stage["task"]) for stage in MILESTONES):
            self.blocked = "Нарушена последовательность наблюдаемых этапов: " + key
        else:
            self.unmapped = key

    @property
    def allowed(self):
        return self.index >= 0 and not self.blocked and self.unmapped is None

    def snapshot(self):
        return {
            "stage": self.index + 1,
            "total": len(MILESTONES),
            "stage_id": (self.optional_stage or MILESTONES[self.index]["id"]) if self.index >= 0 else None,
            "next_task": MILESTONES[self.index + 1]["task"] if self.index + 1 < len(MILESTONES) else None,
            "blocked": self.blocked,
            "unmapped": self.unmapped,
            "allowed": self.allowed,
            "completed": False, # no verified live completion event
        }

def skip_label(text):
    value = task_key(text)
    return any(s in value for s in ("пропуст", "пропуск", "сократ", "прекратить обучение",
                                     "закончить обучение", "завершить обучение", "stopq"))
