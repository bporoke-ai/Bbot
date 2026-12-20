"""First 24/7 visit from blackhubadmin-pixel/raksamp, story_medkit.FirstShop.

One controller owns the cashier, guide 22, the personal inventory, the door
and the outside call. Only a new quest caption advances the shop objectives.
"""
import math
import re

from story_actions import active_dialog
from story_gps import point
from story_guard import free_option, skip_label, task_key
from story_kiosk import PRICE

FIRST_SHOP_STAGES = {"medkit_buy", "medkit_use", "exit_shop"}
BUY = "купить аптечку"
USE = "откройте инвентарь и примените аптечку"
EXIT = "выйти из магазина"
MEDKIT = 22
HINT_DELAY = 2.9
USE_DELAY = 1.8
MEDKIT_NOTICE = "вы использовали аптечку. здоровье пополнено на 60 единиц"
CASHIER = (1547.1553955, 414.3533325, 1001.0393066)
DOOR = (1544.0500488, 416.29599, 1001.039978)
# Endpoints of the reference medkit and first_exit walks, only for local approach.
COUNTER_WALK = (1546.33, 415.64, 1001.04)
EXIT_WALK = (1544.19, 416.18, 1001.04)
LINES = ("дядя слава: алло! ну что там, жить будешь?",
         "дядя слава: слушай, раз уж я тебе свою",
         "дядя слава: сгоняй в сервис и освежи ей краску.")


def medkit_row(dialog):
    """Find the unique product, allowing the reference's unpriced list format."""
    if (not active_dialog(dialog) or not free_option(dialog)
            or type(dialog.get("dialog_id")) is not int or not 0 <= dialog["dialog_id"] < 65535
            or task_key(dialog.get("dialog_title")) != "магазин 24/7"
            or task_key(dialog.get("dialog_button1")) != "купить"
            or dialog.get("dialog_style") not in (2, 4, 5)
            or not isinstance(dialog.get("dialog_info"), str)
            or any(skip_label(dialog.get(key)) for key in ("dialog_button2", "dialog_info"))):
        return None
    rows = dialog["dialog_info"].replace("\r\n", "\n").split("\n")
    if dialog["dialog_style"] == 5:
        rows = rows[1:]
    found = None
    for index, row in enumerate(rows):
        line = re.sub(r"^\d+[.)]\s*", "", task_key(row))
        if line != "аптечка" and not line.startswith("аптечка "):
            continue
        price = line[len("аптечка"):].strip()
        if price:
            match = PRICE.fullmatch(price)
            if not match or int(match[1]) != 300:
                return None
        if found is not None:
            return None
        found = index
    return found


def medkit_slot(data):
    """Decode only a complete personal interface 33 snapshot, in groups of five."""
    if (not isinstance(data, dict) or type(data.get("o")) is not int or data["o"] != 1
            or data.get("c") or data.get("open") is False or data.get("t") in (16, 17, 23, 34)
            or type(data.get("i", 0)) is not int or data.get("i", 0) != 0):
        return None
    items = data.get("it")
    if not isinstance(items, list) or len(items) % 5:
        return None
    occupied = set()
    found = None
    for i in range(0, len(items), 5):
        # The two trailing metadata fields are opaque to the reference client.
        kind, quantity, slot = items[i:i+3]
        if (type(kind) is not int or type(quantity) is not int or type(slot) is not int
                or not 0 <= slot < 256 or slot in occupied):
            return None
        occupied.add(slot)
        if kind == MEDKIT:
            if quantity <= 0 or found is not None:
                return None
            found = slot
    return found


def marker_near(icons, anchor):
    if not isinstance(icons, dict):
        return None
    matches = set()
    for marker in icons.values():
        if isinstance(marker, dict) and marker.get("type") == 85 and marker.get("style") == 0:
            pos = point(marker.get("position"))
            if pos and math.dist(pos, anchor) <= 3:
                matches.add(pos)
    return matches.pop() if len(matches) == 1 else None


def exit_pickup(pickups):
    if not isinstance(pickups, dict):
        return None
    matches = []
    for pid, row in pickups.items():
        if (type(pid) is not int or pid < 0 or not isinstance(row, dict)
                or row.get("pickup_id", pid) != pid):
            continue
        pos = point((row.get("x"), row.get("y"), row.get("z")))
        if (row.get("model_id") == 19132 and row.get("spawn_type") == 23
                and pos and math.dist(pos, DOOR) <= 2):
            matches.append((pid, pos))
    return matches[0] if len(matches) == 1 else None


def health(api):
    """Optional telemetry, never a trigger for a retry or a quest change."""
    try:
        hp = api.getbothealth()
    except (AttributeError, TypeError, ValueError, RuntimeError, OSError):
        return None
    return hp if type(hp) in (int, float) and 0 <= hp <= 100 else None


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
        self.inv_blocked = False
        self.inv_due = None
        self.slot = None
        self.use_sent = False
        self.inv_closed = False
        self.used_slot = None
        self.notice = False
        self.hp_before = self.hp_after = None
        self.exit_attempts = 0
        self.exit_next = 0.0
        self.walk_point = None
        self.call_type = None
        self.call_expires = None
        self.call_answered = False
        self.line_index = 0
        self.line_due = None
        self.error = None

    @property
    def active(self):
        return self.phase is not None

    def quest(self, task):
        value = task_key(task)
        if value == BUY and not self.active:
            self.phase = "buy"
        elif value == USE and self.phase == "buy":
            self.phase = "use"
            self.walk_point = None
        elif value in (EXIT, "выйти из магазина 24/7", "выйти из магазина '24/7'"):
            if self.phase in ("buy", "use"):
                self.phase = "exit"
                self.walk_point = None
                self.inv_due = self.slot = self.hint_due = None
        elif value not in (BUY, USE):
            self.phase = None
            self.inv_due = self.slot = self.hint_due = None
            self.call_type = self.line_due = None

    def _inventory(self, data, now):
        action = data.get("t")
        closed = data.get("c") == 1 or data.get("open") is False or data.get("o") == 0 or action in (16, 34)
        foreign = action == 17 or type(data.get("i", 0)) is not int or data.get("i", 0) != 0
        if closed or foreign:
            self.inv_blocked = foreign and not closed
            self.slot = self.inv_due = None
            if self.use_sent:  # Never close a replacement window after treatment.
                self.inv_closed = True
        elif self.phase == "use" and not self.use_sent:
            if data.get("o") == 1:
                self.inv_blocked = False
                self.inv_open = True
                slot = medkit_slot(data)
                if slot != self.slot:
                    self.slot = slot
                    self.inv_due = now + USE_DELAY if slot is not None else None
            elif "it" in data or (action is not None and action not in (20, 33)):
                self.slot = self.inv_due = None

    def ui(self, iid, data, now, interior):
        """Consume only first-visit UI so a second handler cannot answer it."""
        if not self.active or not isinstance(data, dict):
            return False
        opening = data.get("o") == 1 and not data.get("c")
        if iid == 87 and self.phase in ("buy", "use"):
            if data.get("id", MEDKIT) != MEDKIT:
                if opening:
                    self.hint_due = None
                return False
            if opening and data.get("id") == MEDKIT:
                if self.hint_due is None and not self.hint_sent:
                    self.hint_due = now + HINT_DELAY
            elif data.get("c") == 1 or data.get("o") == 0:
                self.hint_due = None
                return False  # Also clear any previously displayed general guide.
        elif iid == 33:
            self._inventory(data, now)
        elif (iid == 13 and self.phase in ("use", "exit") and opening and data.get("t") == 3
              and not data.get("k") and task_key(data.get("i")).rstrip(".") == MEDKIT_NOTICE):
            self.notice = True
        elif iid == 65 and self.phase in ("exit", "call") and not self.call_answered:
            kind = data.get("t")
            if (interior == 0 and opening and task_key(data.get("h")) == "дядя слава"
                    and task_key(data.get("b")) == "ответить" and free_option(data)
                    and type(kind) is int and 0 <= kind <= 255):
                self.phase = "call"
                if kind != self.call_type:
                    self.call_type = kind
                    self.call_expires = now + 10
            else:
                self.call_type = None
        elif iid == 114 and self.phase == "call" and self.call_answered:
            duration = data.get("d")
            if (opening and not data.get("b") and not skip_label(data.get("t"))
                    and self.line_index < len(LINES) and task_key(data.get("t")).startswith(LINES[self.line_index])
                    and type(duration) in (int, float) and 0 < duration <= 60):
                if self.line_due is None:
                    self.line_due = now + duration
            else:
                self.line_due = None
        else:
            return False
        return True

    def describe(self):
        if not self.use_sent and not self.notice:
            return self.error
        parts = ["Аптечка"]
        if self.used_slot is not None:
            parts.append(f"слот {self.used_slot}")
        if self.error:
            parts.append(self.error)
        elif self.notice:
            parts.append("сервер подтвердил лечение")
        else:
            parts.append("запрос отправлен")
        if self.hp_before is not None and self.hp_after is not None:
            parts.append(f"HP {self.hp_before:g} → {self.hp_after:g}")
        return " · ".join(parts)

    def _failed(self, message):
        self.error = message
        return "shop_med_failed", message

    def _walk(self, api, target, distance):
        if self.walk_point != target:
            self.walk_point = target
            api.MoveToCoord(*target, mode="walk", completion_distance=distance, stop_on_dialog=True)

    def _buy(self, api, icons, pos, frozen, dialog, current):
        if self.buy_sent:
            return "shop_med_buy", "Аптечка выбрана, жду подсказку или задание"
        if dialog is not None:
            row = medkit_row(dialog)
            if row is None or api.GetDialog() != dialog or not current():
                return "shop_med_wait", "Жду однозначную строку аптечки в магазине 24/7"
            self.buy_sent = True
            self.buy_dialog = dict(dialog)
            if not api.SendDialogResponse(r=1, l=row):
                return self._failed("Не удалось выбрать аптечку")
            return "shop_med_buy", "Выбрана аптечка в диалоге магазина"
        if frozen is True or api.getbottargetposition() is not None or not current():
            return "shop_med_wait", "Жду остановки у кассы"
        target = marker_near(icons, CASHIER)
        radius = 2
        if target is None:
            target, radius = COUNTER_WALK, 0.65
            if frozen is not False or math.dist(pos, target) > 5:
                return "shop_med_wait", "Жду управление у кассы"
        if math.dist(pos, target) > radius:
            self._walk(api, target, radius / 2)
            return "shop_med_walk", "Подхожу к списку товаров"
        if not self.buy_open:
            self.buy_open = True
            api.sendchat("/buy")
            return "shop_med_buy", "Команда /buy отправлена"
        return "shop_med_buy", "Жду диалог магазина 24/7"

    def _dialog(self, api, answered):
        dialog = api.GetDialog()
        if active_dialog(dialog) and dialog != answered and dialog != self.buy_dialog:
            return dialog

    def _use(self, api, session, now, current, answered_dialog):
        if self.use_sent or self.notice:
            return "shop_med_use", self.describe()
        if self.inv_blocked or api.getbottargetposition() is not None or not current():
            return "shop_med_wait", "Жду остановки и доступа к личному инвентарю"
        if not self.inv_open:
            self.inv_open = True
            if not api.open_inventory():
                return self._failed("Не удалось открыть инвентарь")
            return "shop_med_inv", "Инвентарь запрошен"
        if self.slot is None or self.inv_due is None or now < self.inv_due:
            return "shop_med_inv", "Жду аптечку в актуальном инвентаре"
        # Reads may dispatch synchronous callbacks, including moves and closes.
        slot, due = self.slot, self.inv_due
        before = health(api)
        if (api.getbottargetposition() is not None or api.getbotinterior() != 1
                or api.getbotsyncstate() != "onfoot" or self._dialog(api, answered_dialog) is not None
                or not api.is_connected() or not current() or self.phase != "use"
                or self.use_sent or self.notice or (slot, due) != (self.slot, self.inv_due)):
            return "shop_med_wait", "Жду актуальный слот аптечки"
        self.use_sent = True
        self.used_slot, self.hp_before = slot, before
        if not session.send_json(33, {"ga": MEDKIT, "os": slot, "s": slot, "t": 19},
                                 packet_name="interface_medkit_use"):
            return self._failed("Не удалось отправить применение аптечки")
        return "shop_med_use", self.describe()

    def _exit(self, api, session, frozen, pos, now, current):
        if self.use_sent and not self.inv_closed:
            self.inv_closed = True
            if not session.send_json(33, {"t": 16}, packet_name="interface_inventory_close"):
                return self._failed("Не удалось закрыть инвентарь")
            return "shop_med_exit", "Отправлено закрытие инвентаря"
        if frozen is True or self.inv_blocked or api.getbottargetposition() is not None:
            return "shop_med_exit", "Жду доступное управление"
        pickup = exit_pickup(api.getallpickups())
        if not current() or api.getbotinterior() != 1:
            return "shop_med_wait", "Жду координаты магазина"
        if pickup is None:
            if frozen is False and 0.65 < math.dist(pos, EXIT_WALK) <= 5:
                self._walk(api, EXIT_WALK, 0.4)
                return "shop_med_exit", "Подхожу к выходу по записи"
            return "shop_med_exit", "Жду однозначную точку выхода"
        pid, target = pickup
        if math.dist(pos, target) > 0.9:
            self._walk(api, target, 0.5)
            return "shop_med_exit", "Подхожу к точке выхода"
        if self.exit_attempts < 2 and now >= self.exit_next:
            self.exit_attempts += 1
            self.exit_next = now + 1.2
            api.SendPickup(pid)
            return "shop_med_exit", f"Выход из 24/7 · ID {pid} · попытка {self.exit_attempts}/2"
        return "shop_med_exit", "Жду переход на улицу"

    def _call(self, session, now):
        if self.call_type is not None and not self.call_answered and now <= self.call_expires:
            self.call_answered = True
            if not session.send_json(65, {"b": 1, "t": self.call_type},
                                     packet_name="interface_call_notification_response"):
                return self._failed("Ответ на звонок не отправлен")
            return "shop_med_call", "Отправлен ответ на второй звонок Славы"
        if self.line_due is not None and now >= self.line_due:
            self.line_due = None
            self.line_index += 1
            if not session.send_json(114, {"c": 1}, packet_name="interface_npc_dialog_response"):
                return self._failed("Завершение реплики не отправлено")
            return "shop_med_call", f"Завершена реплика Славы {self.line_index}/{len(LINES)}"
        return "shop_med_call", "Жду звонок или следующую реплику Славы"

    def tick(self, api, session, icons, frozen, now, *, current=lambda: True,
             answered_dialog=None, can_reply=True):
        """Return status and detail. Only the door permits a second attempt."""
        if self.error:
            return "shop_med_failed", self.error
        try:
            return self._step(api, session, icons, frozen, now, current, answered_dialog, can_reply)
        except (OSError, RuntimeError, ValueError) as exc:
            # Delivery is uncertain when a sender raises after queuing a packet.
            return self._failed(f"Ошибка 24/7 · {type(exc).__name__} · повтор отключён")

    def _step(self, api, session, icons, frozen, now, current, answered_dialog, can_reply):
        if not self.active or not api.is_connected():
            self.slot = self.inv_due = None
            return "shop_med_wait", "Жду соединение и задание"
        interior = api.getbotinterior()
        if self.use_sent:
            self.hp_after = health(api)
        if self.phase in ("exit", "call") and interior == 0:
            self.phase = "call"
            if can_reply and current():
                return self._call(session, now)
            return "shop_med_wait", "Жду активное задание на улице"
        pos = point(api.getbotposition())
        if interior != 1 or api.getbotsyncstate() != "onfoot" or pos is None:
            return "shop_med_wait", "Жду пешее состояние в интерьере магазина"
        dialog = self._dialog(api, answered_dialog)
        if not current() or (dialog is not None and self.phase != "buy"):
            return "shop_med_wait", "Жду закрытия диалога"
        if self.hint_due is not None:
            if now < self.hint_due or not can_reply:
                return "shop_med_hint", "Жду окончания подсказки аптечки"
            self.hint_sent = True
            self.hint_due = None
            if not session.send_json(87, {"c": 1}, packet_name="interface_medkit_hint_close"):
                return self._failed("Не удалось закрыть подсказку аптечки")
            return "shop_med_hint", "Отправлено закрытие подсказки аптечки"
        if self.phase == "buy":
            return self._buy(api, icons, pos, frozen, dialog, current)
        if self.phase == "use":
            return self._use(api, session, now, current, answered_dialog)
        if self.phase == "exit":
            return self._exit(api, session, frozen, pos, now, current)
        return "shop_med_wait", "Жду выхода на улицу"
