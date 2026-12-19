"""Native tutorial palette and Slava's timed lines from the RakSAMP reference."""
import math

from story_gps import point
from story_guard import task_key

GARAGE = (2314.32, -2607.41, 20.98)
# The recorded black preset is quoted at zero. Field m on opening is the balance.
BLACK = "FF000000"
LINES = {
    "drive_shop": ("аккуратней там за рулем",),
    "exit_shop": ("алло! ну что там, жить будешь?", "слушай, раз уж я тебе свою",
                  "сгоняй в сервис и освежи ей краску"),
    "drive_style": ("цвет посолидней подбери", "мокрый асфальт", "у молодежи модный"),
    "after_paint": ("алло! блин, я же совсем забыл!", "там в 'ласточке' бензина", "срочно езжай на заправку"),
    "leave_fuel": ("ну что, на месте? и даже толкать не пришлось", "тогда канистру прикупи",
                   "и ремонтный набор не забудь"),
    "enter_second_car": ("слушай, а как у тебя с деньгами?", "если хочешь заработать"),
}


def line_duration(stage, index, data):
    lines = LINES.get(stage, ())
    text = task_key(data.get("t"))
    seconds = data.get("d")
    if (index < len(lines) and text.startswith("дядя слава:") and lines[index] in text
            and type(seconds) in (int, float) and 0 < seconds <= 60):
        return seconds


def free_option(row):
    return (isinstance(row, dict) and row.get("currency", "RUB_GAME") == "RUB_GAME"
            and not any(row.get(k) for k in ("paid", "premium", "donate", "disabled"))
            and row.get("available", True) and row.get("enabled", True)
            and all(str(row[k]).strip() in ("0", "0.0") for k in ("price", "cost", "total") if k in row))


def black_available(data):
    if not free_option(data):
        return False
    if "colors" not in data:
        return True
    colors = data["colors"]
    if not isinstance(colors, list):
        return False
    black = [c for c in colors if isinstance(c, dict)
             and (c.get("rgb") == [0, 0, 0] or c.get("argb") == BLACK)]
    return len(black) == 1 and free_option(black[0])


class TutorialGarage:
    def __init__(self):
        self.arrived = False
        self.opened = None
        self.blocked = self.sent = self.closed = self.failed = False

    def progress(self, data, position, driver):
        pos = point(position)
        if (driver and pos and math.dist(pos, GARAGE) <= 35 and data.get("o") == 1
                and not data.get("c") and not data.get("k") and data.get("t") == 3 and data.get("s") == -1
                and data.get("b") == 0 and task_key(data.get("i")).rstrip(".") == "прогресс сохранен"):
            self.arrived = True

    def palette(self, data, now):
        if not self.arrived:
            return
        if data.get("c") == 1 or data.get("open") is False:
            self.opened = None
            self.closed = self.sent
        elif not self.sent:
            if data.get("o") == 1 and self.opened is None:
                self.opened = now
                self.blocked = False
            if self.opened is not None and (not black_available(data)
                                            or not black_available(data.get("menu", {}))):
                self.blocked = True

    def tick(self, api, now, current):
        if self.failed:
            return "Стайлинг · движок отклонил покраску, повтор отключён"
        if self.closed:
            return ("Стайлинг · меню закрыто, жду выезда" if api.getbotinterior() != 0
                    else "Стайлинг · жду звонка или следующего задания")
        if self.sent:
            return "Стайлинг · запрос отправлен, жду закрытия палитры игрой"
        opened = self.opened
        if opened is None:
            return "Стайлинг · жду открытия палитры"
        if self.blocked:
            return "Стайлинг · цена или доступность чёрного цвета не подтверждена"
        if api.getbotinterior() != 1 or now < opened + 2.6 or api.getbottargetposition() is not None:
            return "Стайлинг · жду загрузки гаража и остановки"
        # Reading the live interior can overlap a close or a quest change.
        if not current() or self.opened != opened or self.blocked:
            return "Стайлинг · палитра изменилась"
        # Selection and confirmation are a single action on interface 28.
        self.sent = True
        try:
            self.failed = not api.session.send_json(28, {"d": BLACK, "m": 0, "t": 1},
                                                    packet_name="interface_tutorial_paint")
        except Exception:
            self.failed = True
            raise
        return ("Стайлинг · движок отклонил покраску, повтор отключён" if self.failed else
                "Стайлинг · запрос отправлен, жду закрытия палитры игрой")
