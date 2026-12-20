"""First shop after entry in the Uncle Slava story.
Reference PCAP elapsed 145–191s and video 39074.mp4 01:45–02:30.
All item slots, pickup IDs and call types are resolved from live server data.
"""
import math
from story_live import norm
from story_route import valid_position, slava_call_type, finish_call_line
from story_dialogs import choose
from story_paths import POINTS

BUY = "купить аптечку"
USE = "откройте инвентарь и примените аптечку"
EXIT = "выйти из магазина"
CASHIER = (1547.1553955, 414.3533325, 1001.0393066)
DOOR = (1544.0500488, 416.29599, 1001.039978)
MEDKIT = 22
INVENTORY_CLOSE = (16, 34)
SLOT_CHANGES = (4, 5, 17, 18, 19, 23, 24, 27, 32)


def medkit_slot(data):
    # PCAP: flat groups of 5: item type, quantity, slot, two metadata fields.
    if (not isinstance(data, dict) or type(data.get("o")) is not int or data.get("o") != 1
            or type(data.get("i", 0)) is not int or data.get("i", 0) != 0
            or data.get("c") == 1 or data.get("t") in INVENTORY_CLOSE + SLOT_CHANGES):
        return None
    items = data.get("it")
    if not isinstance(items, list) or len(items) % 5:
        return None
    matches = set()
    for i in range(0, len(items), 5):
        kind, qty, slot = items[i:i+3]
        if (type(kind) is int and kind == MEDKIT and type(qty) is int and qty > 0
                and type(slot) is int and 0 <= slot < 256):
            matches.add(slot)
    return next(iter(matches)) if len(matches) == 1 else None

def marker_near(icons, anchor):
    matches = set()
    for marker in (icons or {}).values():
        if isinstance(marker, dict) and marker.get("type") == 85 and marker.get("style") == 0:
            point = marker.get("position")
            if valid_position(point) and math.dist(point, anchor) <= 3:
                matches.add(tuple(point))
    return next(iter(matches)) if len(matches) == 1 else None

def exit_pickup(pickups):
    matches = []
    for pid, row in (pickups or {}).items():
        if type(pid) is not int or pid < 0 or not isinstance(row, dict):
            continue
        p = tuple(row.get(k) for k in ("x", "y", "z"))
        if (row.get("model_id") == 19132 and row.get("spawn_type") == 23
                and valid_position(p) and math.dist(p, DOOR) <= 2):
            matches.append((pid, p))
    return matches[0] if len(matches) == 1 else None

LINES = ("дядя слава: алло! ну что там, жить будешь?",
         "дядя слава: слушай, раз уж я тебе свою",
         "дядя слава: сгоняй в сервис и освежи ей краску.")

class FirstShop:
    def __init__(self):
        self.reset()

    def reset(self):
        self.phase = None
        self.buy_open = False
        self.buy_sent = False
        self.buy_dialog = None
        self.hint_due = None
        self.hint_sent = False
        self.inv_open = False
        self.inv_due = None
        self.slot = None
        self.use_sent = False
        self.inv_closed = False
        self.exit_attempts = 0
        self.exit_next = 0.0
        self.walk_point = None
        self.call_type = None
        self.call_answered = False
        self.line_index = 0
        self.line_due = None
        self.error = None

    @property
    def active(self):
        return self.phase is not None

    def quest(self, task):
        value = norm(task)
        if value == BUY:
            if not self.active:
                self.phase = "buy"
        elif self.active and value == USE:
            self.phase = "use"
            self.walk_point = None
        elif self.active and value in (EXIT, "выйти из магазина 24/7", "выйти из магазина '24/7'"):
            if self.phase not in ("exit", "call"):
                self.phase = "exit"
                self.walk_point = None
        elif self.active and value == "сесть в автомобиль" and self.phase == "call":
            self.phase = None
        elif self.active and value and value not in (BUY, USE, EXIT):
            self.phase = None

    def ui(self, iid, data, now, interior):
        if not self.active or not isinstance(data, dict):
            return
        if iid == 87 and self.phase == "buy" and data.get("o") == 1 and data.get("id") == 22:
            if self.hint_due is None:
                self.hint_due = now + 2.9
        elif iid == 33 and self.phase == "use" and not self.use_sent:
            # The engine caches only the open flag. During the delay a trade,
            # move or close can invalidate the previously observed slot.
            if ("o" in data or "i" in data or "it" in data or data.get("c") == 1
                    or data.get("t") in INVENTORY_CLOSE + SLOT_CHANGES):
                slot = medkit_slot(data)
                if slot != self.slot:
                    self.slot = slot
                    self.inv_due = now + 1.8 if slot is not None else None
        elif iid == 65 and self.phase in ("exit", "call") and interior == 0:
            kind = slava_call_type(data)
            if kind is not None and not self.call_answered:
                self.phase = "call"
                self.call_type = kind
        elif iid == 114 and self.phase == "call" and self.call_answered and data.get("o") == 1:
            duration = data.get("d")
            if (self.line_index < len(LINES) and self.line_due is None
                    and norm(data.get("t")).startswith(LINES[self.line_index])
                    and type(duration) in (int, float) and math.isfinite(duration) and 0 < duration <= 60):
                self.line_due = now + duration

    def tick(self, api, session, icons, frozen, now):
        """Return status, detail. All sends are one-shot except bounded exit retry."""
        if self.error:
            return "shop_med_failed", self.error
        if not api.is_connected():
            return "shop_med_wait", "ожидается соединение"
        interior = api.getbotinterior()
        pos = api.getbotposition()
        if self.phase in ("exit", "call") and interior == 0:
            self.phase = "call"
        if self.phase == "call":
            if interior != 0:
                return "shop_med_wait", "ожидается выход на улицу"
            if self.call_type is not None and not self.call_answered:
                self.call_answered = True
                if not session.send_json(65, {"b": 1, "t": self.call_type}, packet_name="interface_call_notification_response"):
                    self.error = "ответ на звонок не отправлен"
                return "shop_med_call", "ответ на второй звонок Славы отправлен"
            if self.line_due is not None and now >= self.line_due:
                self.line_due = None
                self.line_index += 1
                if not finish_call_line(session):
                    self.error = "завершение реплики не отправлено"
                return "shop_med_call", "завершена реплика %d/3" % self.line_index
            return "shop_med_call", "ожидание звонка или следующей реплики"
        if interior != 1 or api.getbotsyncstate() != "onfoot" or not valid_position(pos):
            return "shop_med_wait", "ожидается пешее состояние в интерьере магазина"
        if self.phase == "buy":
            if self.hint_due is not None:
                if not self.hint_sent and now >= self.hint_due:
                    self.hint_sent = True
                    if not session.send_json(87, {"c": 1}, packet_name="interface_medkit_hint_close"):
                        self.error = "не удалось закрыть подсказку 22"
                    return "shop_med_hint", "подсказка аптечки закрыта"
                return "shop_med_hint", "ожидается окончание подсказки аптечки"
            if self.buy_sent:
                return "shop_med_buy", "покупка отправлена; ждём подсказку 22"
            action = choose(BUY, api.GetDialog())
            if action is not None and action.kind == "shop_medkit":
                self.buy_sent = True
                self.buy_dialog = dict(api.GetDialog())
                if not api.SendDialogResponse(r=1, l=action.value):
                    self.error = "не удалось выбрать аптечку"
                return "shop_med_buy", "выбрана аптечка в диалоге магазина"
            if frozen is True or api.getbottargetposition() is not None:
                return "shop_med_wait", "ожидается управление или завершение движения"
            point = marker_near(icons, CASHIER)
            if point is None:
                point = POINTS["medkit"][-1]
                radius = 0.65
                if frozen is not False or math.dist(pos, point) > 5:
                    return "shop_med_wait", "ожидается управление у кассы"
            else:
                radius = 2
            if math.dist(pos, point) > radius:
                if self.walk_point != point:
                    self.walk_point = point
                    api.MoveToCoord(*point, mode="walk", completion_distance=radius / 2, stop_on_dialog=True)
                return "shop_med_walk", "подход к списку товаров"
            if not self.buy_open:
                self.buy_open = True
                api.sendchat("/buy")
                return "shop_med_buy", "команда /buy отправлена"
            return "shop_med_buy", "ожидается диалог Магазин 24/7"
        if self.phase == "use":
            if self.use_sent:
                return "shop_med_use", "аптечка применена; ждём новое задание"
            if not self.inv_open:
                self.inv_open = True
                if not api.open_inventory():
                    self.error = "не удалось открыть инвентарь"
                return "shop_med_inv", "инвентарь запрошен"
            if (self.slot is None or self.inv_due is None or now < self.inv_due
                    or api.getbottargetposition() is not None):
                return "shop_med_inv", "ожидается аптечка в актуальном инвентаре"
            self.use_sent = True
            if not session.send_json(33, {"ga": MEDKIT, "os": self.slot, "s": self.slot, "t": 19},
                                     packet_name="interface_medkit_use"):
                self.error = "не удалось применить аптечку"
            return "shop_med_use", "запрошено применение аптечки, слот %d" % self.slot
        if self.phase == "exit":
            if self.use_sent and not self.inv_closed:
                self.inv_closed = True
                if not session.send_json(33, {"t": 16}, packet_name="interface_inventory_close"):
                    self.error = "не удалось закрыть инвентарь"
                return "shop_med_exit", "инвентарь закрыт"
            if frozen is True or api.getbottargetposition() is not None:
                return "shop_med_exit", "ожидается доступное управление"
            pickup = exit_pickup(api.getallpickups())
            if pickup is None:
                point = POINTS["first_exit"][-1]
                if frozen is False and self.walk_point != point and 0.65 < math.dist(pos, point) <= 5:
                    self.walk_point = point
                    api.MoveToCoord(*point, mode="walk", completion_distance=0.4, stop_on_dialog=True)
                    return "shop_med_exit", "подход к выходу по записи"
                return "shop_med_exit", "ожидается однозначный пикап выхода"
            pid, point = pickup
            if math.dist(pos, point) > 0.9:
                if self.walk_point != point:
                    self.walk_point = point
                    api.MoveToCoord(*point, mode="walk", completion_distance=0.5, stop_on_dialog=True)
                return "shop_med_exit", "подход к пикапу выхода"
            if self.exit_attempts < 2 and now >= self.exit_next:
                self.exit_attempts += 1
                self.exit_next = now + 1.2
                api.SendPickup(pid)
                return "shop_med_exit", "активация пикапа выхода, попытка %d/2" % self.exit_attempts
            return "shop_med_exit", "ожидается переход на улицу"
        return "shop_med_wait", "ожидается задание"
