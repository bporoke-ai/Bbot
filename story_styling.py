"""Recorded route from the first shop to the styling center.

PCAP elapsed 191.398–237.655 seconds; video 39074.mp4 around 02:30–03:40.
Paint and the subsequent call follow the captured sequence at 241.641–261.545s.
"""
import math
from story_live import norm
from story_route import valid_position, finish_call_line, slava_call_type
from story_paths import POINTS

ROUTE = POINTS["styling"]
DESTINATION = (2314.316650390625, -2607.40625, 20.975709915161133)
LINES = ("цвет посолидней подбери", "мокрый асфальт", "у молодежи модный")
# Video shows this ready-made black color at 0 RUB. The menu's m field is
# the account balance, not a quoted price. The capture contains one purchase
# and no separate preview request. Do not generalize to other cars or menus.
PAINT = {"d": "FF000000", "m": 0, "t": 1}
AFTER_PAINT_LINES = (
    "дядя слава: алло! блин, я же совсем забыл!",
    "дядя слава: там в “ласточке” бензина – что воробей напрыскал.",
    "дядя слава: срочно езжай на заправку, а то встанешь посередине дороги!",
)

def tutorial_paint_menu(data):
    """Recognize the normal palette opening, not a special free-paint menu.

    The caller must already be in the styling quest and have a confirmed
    arrival. Vehicle metadata and balance may vary. A positive or unknown
    explicit price is not authorized by this tutorial flow.
    """
    if not isinstance(data, dict) or data.get("o") != 1 or data.get("c") == 1:
        return False
    for key in ("price", "cost"):
        if key in data and (type(data[key]) not in (int, float, str)
                            or str(data[key]).strip() not in ("0", "0.0")):
            return False
    return True


def is_task(task):
    return norm(task).replace("–", "-").replace("—", "-") in (
        "отправиться в стайлинг-центр", "отправиться в стайлинг центр",
        "отправьтесь в стайлинг-центр", "отправьтесь в стайлинг центр",
    )

class StylingDrive:
    def __init__(self):
        self.reset()

    def reset(self):
        self.active = False
        self.index = None
        self.pending = False
        self.error = None
        self.line_index = 0
        self.line_due = None
        self.goal_due = None
        self.goal_sent = False
        self.progress_due = None
        self.progress_sent = False
        self.arrival_seen = False
        self.garage_seen = False
        self.paint_due = None
        self.paint_menu_keys = ()
        self.paint_menu_blocked = False
        self.paint_sent = False
        self.paint_closed = False
        self.exit_seen = False
        self.after_call_type = None
        self.after_call_due = None
        self.after_call_answered = False
        self.after_line_index = 0
        self.after_line_due = None
        self.destination = None
        self.last_detail = None

    def quest(self, task):
        if is_task(task):
            self.active = True
        elif task:
            self.reset()

    def needs_boarding(self, shop, sync, interior):
        """The destination can arrive while the player is still outside the first shop."""
        return (self.active and self.index is None and not self.error
                and not self.arrival_seen and not self.garage_seen and not self.paint_sent
                and shop.use_sent and shop.inv_closed and not shop.error
                and sync == 'onfoot' and interior == 0)

    def ui(self, iid, data, now, interior, pos):
        if not self.active or not isinstance(data, dict):
            return
        if iid == 28 and data.get("o") == 1:
            # Arrival and this exact interface identify the tutorial garage.
            # Cache the opening even if SET_INTERIOR has not arrived yet.
            # The actual purchase still waits for interior 1.
            if self.arrival_seen and interior in (0, 1) and not self.paint_sent:
                self.garage_seen = True
                self.paint_menu_keys = tuple(sorted(str(key) for key in data))
                self.paint_menu_blocked = not tutorial_paint_menu(data)
                if self.paint_menu_blocked:
                    self.paint_due = None
                elif self.paint_due is None:
                    self.paint_due = now + 2.6
            return
        if iid == 28 and data.get("c") == 1:
            if self.paint_sent:
                self.paint_closed = True
            else:
                self.paint_due = None
                self.garage_seen = False
            return
        if iid == 65 and self.paint_sent and self.paint_closed and not self.after_call_answered:
            kind = slava_call_type(data)
            if kind is not None and self.after_call_type is None:
                self.after_call_type = kind
                self.after_call_due = now + 1.0
            elif data.get("c") == 1:
                self.after_call_type = None
                self.after_call_due = None
            return
        if iid == 114 and data.get("o") == 1 and self.after_call_answered:
            duration = data.get("d")
            line = norm(data.get("t"))
            if (self.after_line_index < len(AFTER_PAINT_LINES) and self.after_line_due is None
                    and line == norm(AFTER_PAINT_LINES[self.after_line_index])
                    and type(duration) in (float, int) and math.isfinite(duration) and 0 < duration <= 60):
                self.after_line_due = now + duration
            return
        if iid == 114 and data.get("o") == 1 and self.line_index < len(LINES):
            duration = data.get("d")
            line = norm(data.get("t"))
            if (self.line_due is None and line.startswith("дядя слава:")
                    and LINES[self.line_index] in line
                    and type(duration) in (float, int) and math.isfinite(duration) and 0 < duration <= 60):
                self.line_due = now + duration
        elif iid == 13 and data.get("o") == 1 and data.get("t") == 3 and data.get("s") == -1:
            name = norm(data.get("i"))
            if name == "цель изменена" and data.get("b") == 0 and self.goal_due is None:
                self.goal_due = now + 3.0
            elif (name == "прогресс сохранен" and data.get("b") == 0
                    and valid_position(pos) and math.dist(pos, DESTINATION) <= 35
                    and self.progress_due is None):
                self.arrival_seen = True
                self.progress_due = now + 3.5

    def target(self, icons):
        if not isinstance(icons, dict):
            return
        candidates = set()
        for row in icons.values():
            if isinstance(row, dict) and row.get("type") == 85 and row.get("style") == 0:
                p = row.get("position")
                if valid_position(p) and math.dist(p, DESTINATION) <= 12:
                    candidates.add(tuple(p))
        if len(candidates) == 1:
            self.destination = next(iter(candidates))

    def next_point(self, pos, moving):
        if self.error or self.arrival_seen or self.garage_seen or not valid_position(pos):
            return None
        if self.index is None:
            if math.dist(pos, ROUTE[0]) > 18:
                self.error = "начальная позиция вне записанного маршрута"
                return None
            self.index = 0
        if moving:
            return None
        def point(i):
            return self.destination if i == len(ROUTE)-1 and self.destination is not None else ROUTE[i]
        if self.pending:
            if math.dist(pos, point(self.index)) > 3:
                self.error = "точка маршрута не достигнута"
                return None
            self.pending = False
            self.index += 1
        while self.index < len(ROUTE) and math.dist(pos, point(self.index)) <= (0.8 if self.index == len(ROUTE)-1 else 2.0):
            self.index += 1
        if self.index == len(ROUTE):
            return None
        self.pending = True
        return point(self.index)

    def tick(self, api, session, icons, frozen, npc_busy, now):
        if self.error:
            return "styling_failed", self.error
        if not api.is_connected():
            return "styling_wait", "ожидается соединение"
        # UI replies must run independently of vehicle motion and freeze state.
        if self.line_due is not None and now >= self.line_due:
            self.line_due = None
            self.line_index += 1
            if not finish_call_line(session):
                self.error = "не удалось завершить реплику"
                return "styling_failed", self.error
            return "styling_line", "реплика Славы завершена %d/3" % self.line_index
        if self.goal_due is not None and now >= self.goal_due and not self.goal_sent:
            self.goal_sent = True
            if not session.send_json(13, {"b": 1, "s": -1, "t": 1}, packet_name="interface_notification_response"):
                self.error = "не удалось подтвердить смену цели"
                return "styling_failed", self.error
            return "styling_notice", "смена цели подтверждена"
        if self.progress_due is not None and now >= self.progress_due and not self.progress_sent:
            self.progress_sent = True
            if not session.send_json(13, {"b": 0, "s": -1, "t": 1}, packet_name="interface_notification_response"):
                self.error = "не удалось подтвердить сохранение прогресса"
                return "styling_failed", self.error
            return "styling_notice", "прогресс у гаража подтверждён"
        if self.paint_sent:
            if not self.paint_closed:
                return "styling_paint", "покупка отправлена; ждём закрытие меню сервером"
            if api.getbotinterior() != 0:
                return "styling_exit", "меню закрыто; ожидается автоматический выезд"
            self.exit_seen = True
            if (self.after_call_type is not None and not self.after_call_answered
                    and now >= self.after_call_due):
                self.after_call_answered = True
                if not session.send_json(65, {"b": 1, "t": self.after_call_type},
                                         packet_name="interface_call_notification_response"):
                    self.error = "ответ после покраски не отправлен"
                    return "styling_failed", self.error
                return "styling_after_call", "ответ на звонок после покраски отправлен"
            if self.after_line_due is not None and now >= self.after_line_due:
                self.after_line_due = None
                self.after_line_index += 1
                if not finish_call_line(session):
                    self.error = "не удалось завершить реплику после покраски"
                    return "styling_failed", self.error
                return "styling_after_call", "завершена реплика после покраски %d/3" % self.after_line_index
            if self.after_line_index == len(AFTER_PAINT_LINES):
                return "styling_after_call", "звонок завершён; ждём задание «Ехать на заправку»"
            return "styling_after_call", "ожидается звонок или очередная реплика Славы"
        if self.garage_seen:
            if self.paint_menu_blocked:
                return "styling_inside", "покупка остановлена: меню содержит ненулевую или неизвестную явную цену"
            if self.paint_due is None:
                return "styling_inside", "ожидается открытие палитры"
            if api.getbotinterior() != 1 or now < self.paint_due:
                return "styling_inside", "обычное меню цветов открыто; ожидается загрузка гаража"
            self.paint_sent = True
            if not session.send_json(28, dict(PAINT), packet_name="interface_tutorial_paint"):
                self.error = "запрос покраски не отправлен"
                return "styling_failed", self.error
            return "styling_paint", "выбран чёрный цвет; подтверждение покупки по записи отправлено"
        if api.getbotinterior() != 0:
            return "styling_inside", "сервер сменил интерьер; ожидается меню стайлинга"
        if self.arrival_seen:
            return "styling_arrived", "сервер сохранил прогресс; ожидается загрузка гаража"
        if api.getbotsyncstate() != "vehicle" or frozen is True or npc_busy:
            return "styling_wait", "ожидается управление автомобилем"
        pos = api.getbotposition()
        moving = api.getbottargetposition() is not None
        # The target is stable while a movement request is in flight.
        if not self.pending:
            self.target(icons)
        p = self.next_point(pos, moving)
        if self.error:
            return "styling_failed", self.error
        if p is not None:
            api.MoveToCoord(*p, mode="vehicle", completion_distance=0.5 if self.index == len(ROUTE)-1 else 1.5,
                            stop_on_dialog=True)
            return "styling_moving", "точка %d/%d" % (self.index+1, len(ROUTE))
        if self.index == len(ROUTE):
            return "styling_arrived", "достигнута точка стайлинг-центра; ждём переход"
        return "styling_moving", "движение к точке %d/%d" % ((self.index or 0)+1, len(ROUTE))
