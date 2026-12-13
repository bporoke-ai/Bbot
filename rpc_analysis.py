"""Read-only observations for one RakBbot worker. No game/network calls."""
import time
from collections import deque
from threading import RLock

from game_interaction import REPLY_WINDOW
from story_kiosk import FOOD_GUIDE_ID, KIOSK_GUIDE_INTERFACE, TITLES
from transport_diagnostics import reliability_label
from tutorial import normalize

GUIDE = "интерфейс " + str(KIOSK_GUIDE_INTERFACE)
NOTICE = "уведомление"
DIALOG = "диалог"


def number(value):
    return int(value) if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 2**32-1 else None


class Analysis:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = RLock()
        self.last_kiosk = None
        self.reset()

    def reset(self, kiosk=False):
        with self.lock:
            self.start = self.clock()
            self.kiosk = kiosk
            self.ended = False
            self.events = deque(maxlen=18)
            self.attempt = 0
            self.requested = None
            self.result = ""
            self.rpc_counts = {}
            self.extra = 0
            self.wire = {}
            self.hints = {}
            self.menu = ""
            self.food_packet = False
            self.guide_packet = False
            self.offer = False
            self.dialog_menu = False
            if kiosk:
                self._log("Задание у киоска")

    def reconnect(self):
        with self.lock:
            self.last_kiosk = None
            self.reset()

    def _log(self, text):
        if not self.events or self.events[-1][1] != text:
            self.events.append((round(self.clock()-self.start, 2), text))

    def quest(self, kiosk):
        with self.lock:
            if kiosk:
                self.last_kiosk = None
                self.reset(True)
            elif self.kiosk and not self.ended:
                self._log("Задание сменилось")
                self.ended = True
                self.last_kiosk = self.snapshot()

    def begin(self, source, method, target):
        with self.lock:
            if not self.kiosk or self.ended:
                self.reset()
            self.attempt += 1
            self.requested = self.clock()
            self.result = "вызван"
            self.rpc_counts.clear()
            self.extra = 0
            self.wire.clear()
            label = source if source in ("Ларёк", "Дядя Слава", "Управление", "Парковка") else "Игра"
            kind = "Pickup" if method == "pickup" else "Interaction"
            dest = number(target)
            self._log(f"№{self.attempt} · {label} · {kind} {dest if dest is not None else '—'}")
            return self.requested, self.attempt

    def finish(self, ticket, accepted):
        with self.lock:
            if ticket != (self.requested, self.attempt):
                return
            self.result = "принят движком" if accepted else "отклонён или прерван"
            self._log("Вызов " + self.result)

    def _window(self):
        return (not self.ended and self.requested is not None
                and self.clock()-self.requested <= REPLY_WINDOW)

    def rpc(self, rpc_id, size, known):
        with self.lock:
            if not self._window() or number(rpc_id) is None or number(size) is None:
                return
            key = (int(rpc_id), size, bool(known))
            if key not in self.rpc_counts and len(self.rpc_counts) >= 12:
                self.extra += 1
                return
            if not self.rpc_counts:
                self._log(f"Первый входящий RPC {int(rpc_id)} · {size} Б")
            self.rpc_counts[key] = self.rpc_counts.get(key, 0) + 1

    def packet(self, ui, ids):
        with self.lock:
            if self.ended or number(ui) is None:
                return
            if self._window() and (ui in self.wire or len(self.wire) < 16):
                self.wire[int(ui)] = self.wire.get(ui, 0) + 1
            if self.kiosk:
                if ui == ids.SHOP_FOOD and not self.food_packet:
                    self.food_packet = True
                    self._log("Получен пакет меню еды")
                if ui == KIOSK_GUIDE_INTERFACE and not self.guide_packet:
                    self.guide_packet = True
                    self._log(f"Получен пакет · {GUIDE}")

    def _hint(self, kind, state):
        if ("открыта" in state and self.hints.get(kind) in
                ("запрошено закрытие", "запрос принят движком", "ошибка запроса закрытия")):
            return
        if self.hints.get(kind) != state:
            self.hints[kind] = state
            self._log(f"{kind.capitalize()} · {state}")

    def _close(self, kind):
        if self.hints.get(kind) not in (None, "окно сменилось", "закрытие подтверждено"):
            self._hint(kind, "закрытие подтверждено")

    def action(self, key, state):
        with self.lock:
            if not self.kiosk or self.ended:
                return
            if key == "kiosk_guide_close":
                kind = GUIDE
            elif key == "food_hint":
                kind = NOTICE
            elif key == "food_hint_draw":
                kind = "нижняя кнопка «Еда и голод»"
                if state == "start":
                    self._hint(kind, "открыта")
            elif key == "food_hint_dialog":
                kind = DIALOG
            else:
                return
            if kind is None or kind not in self.hints:
                return
            label = {"start": "запрошено закрытие", "ok": "запрос принят движком",
                     "fail": "ошибка запроса закрытия"}[state]
            # The game can emit a close synchronously, before the API returns.
            if self.hints[kind] in ("закрытие подтверждено", "окно сменилось"):
                self._log(f"{kind.capitalize()} · {label}")
            else:
                self._hint(kind, label)

    def _menu(self, state):
        if self.menu != state:
            self.menu = state
            self._log("Киоск · " + state)

    def dialog(self, dialog_id, style, title):
        with self.lock:
            if self.ended or not (self.kiosk or self._window()):
                return
            if dialog_id in (None, -1, 65535):
                self._dialog_closed()
                return
            self._log("Получен диалог")
            if not self.kiosk:
                return
            name = normalize(title).strip(" .:!")
            if self.dialog_menu and name not in TITLES:
                self.dialog_menu = False
                self._menu("окно меню сменилось")
            if name == "еда и голод" and style == 0:
                self._hint(DIALOG, "«Еда и голод» открыта")
            else:
                self._replace(DIALOG)
            if name in TITLES and style in (2, 4, 5):
                self.dialog_menu = True
                self._menu("открыт список в диалоге")

    def _replace(self, kind):
        if kind in self.hints and self.hints[kind] != "закрытие подтверждено":
            self._hint(kind, "окно сменилось")

    def _dialog_closed(self):
        self._close(DIALOG)
        if self.dialog_menu:
            self.dialog_menu = False
            self._menu("диалог меню закрыт")

    def offer_seen(self):
        with self.lock:
            if self.kiosk and not self.ended and not self.offer:
                self.offer = True
                self._log("Игра предложила выбрать еду")

    def ui(self, ui, data, ids, run):
        """Called after the normal game handlers have interpreted the event."""
        with self.lock:
            if self.ended or not (self.kiosk or self._window()):
                return
            opened = data.get("o") == 1
            closed = not opened and data.get("c") == 1
            if ui in (ids.NPC_DIALOG, ids.DIALOG_NPC):
                self._log("Окно NPC" + (" закрыто" if closed else " получено"))
            if not self.kiosk or run is None:
                return
            if ui == KIOSK_GUIDE_INTERFACE:
                self.guide_packet = True
                if closed and run.guide_close_confirmed:
                    self._close(GUIDE)
                elif opened and run.guide_open and data.get("id") == run.guide_id:
                    food = run.guide_id in (FOOD_GUIDE_ID, str(FOOD_GUIDE_ID))
                    self._hint(GUIDE, "подсказка о еде открыта" if food else "другая подсказка открыта")
            elif ui == ids.NOTIFICATION:
                if closed:
                    self._close(NOTICE)
                elif opened and "еда и голод" in normalize(data.get("i")):
                    self._hint(NOTICE, "«Еда и голод» открыта" if run.food_hint is not None
                               else "«Еда и голод» · кнопка не распознана")
                elif opened:
                    self._replace(NOTICE)
                if run.food_notice_at is not None:
                    self.offer_seen()
            elif ui == ids.DIALOG_MENU and closed:
                self._dialog_closed()
            elif ui == ids.SHOP_FOOD:
                self.food_packet = True
                if run.open:
                    self.dialog_menu = False
                    if run.unsafe:
                        self._menu("открыто, валюта не подтверждена")
                    elif run.rows is None:
                        self._menu("открыто, список ещё не получен")
                    elif run.rows:
                        self._menu(f"открыто, строк в списке — {len(run.rows)}")
                    else:
                        self._menu("открыто, список пуст или не распознан")
                elif run.closed:
                    self._menu("меню закрыто")

    def _summary(self, window):
        if self.ended:
            return "Задание сменилось. Последнее состояние меню — " + (self.menu or "не замечено") + "."
        if self.kiosk and self.menu:
            return "Меню киоска — " + self.menu + "."
        if self.result == "отклонён или прерван":
            return "Движок не принял взаимодействие или произошла ошибка."
        if self.kiosk:
            if self.food_packet:
                return "Пакет меню поступил, открытие не подтверждено."
            if self.offer:
                return "Есть предложение выбрать еду. Меню пока не видно."
            if self.hints:
                if all(v == "закрытие подтверждено" for v in self.hints.values()):
                    return "Подсказка закрыта. Меню пока не поступило."
                if "ошибка запроса закрытия" in self.hints.values():
                    return "Запрос закрытия не прошёл. Меню ещё не поступило."
                if "запрос принят движком" in self.hints.values():
                    return "Запрос принят, подтверждения закрытия пока нет."
                return "Подсказка замечена. Меню пока не поступило."
            if self.guide_packet:
                return "Есть пакет подсказки, открытие не распознано."
        if not self.attempt:
            return "Ожидаю первого взаимодействия."
        if self.kiosk:
            return ("Жду подсказку или меню." if window else
                    "После взаимодействия нет подтверждения подсказки или меню.")
        return "Сбор событий после нажатия." if window else "Сбор событий по последнему нажатию завершён."

    def previous(self):
        with self.lock:
            return self.last_kiosk if not self.kiosk else None

    def snapshot(self):
        with self.lock:
            window = self._window()
            return {"summary": self._summary(window), "kiosk": self.kiosk,
                    "elapsed": int(self.clock() - self.start),
                    "guide": self.guide_packet, "hints": dict(self.hints),
                    "attempt": self.attempt, "result": self.result,
                    "events": list(self.events), "window": window,
                    "rpc": [[*k, count] for k, count in self.rpc_counts.items()],
                    "other": self.extra, "ui": list(self.wire.items())}


def format_analysis(details, previous=False):
    view = details.get("previous_kiosk" if previous else "rpc_analysis")
    if previous and not view:
        return "Нет сохранённого отчёта о киоске для этого подключения."
    if not view:
        return ("Нет данных. Включите сюжет Дяди Славы и запустите бота с анализатором. "
                "После запуска подождите обновления статуса.")
    lines = (["Последний этап киоска"] if previous else []) + [view["summary"]]
    if view["kiosk"]:
        lines.append(f"Интерфейс {KIOSK_GUIDE_INTERFACE} — " + ("получен" if view["guide"] else "не замечен"))
        for channel, state in view["hints"].items():
            lines.append(f"• {channel.capitalize()} — {state}")
    if view["attempt"]:
        lines += ["", f"Последнее нажатие №{view['attempt']} · вызов {view['result']}",
                  f"Входящие RPC за первые {REPLY_WINDOW:g} с" + (" · сбор идёт" if view["window"] else "")]
        if not view["rpc"]:
            lines.append("Событий RPC не замечено.")
        for ident, size, known, count in view["rpc"]:
            lines.append(f"• ID {ident} · {size} Б × {count} · " + ("есть парсер" if known else "неизвестный"))
        if view["other"]:
            lines.append(f"Других событий RPC — {view['other']}")
        if view["ui"]:
            lines.append("Пакеты интерфейсов — " + ", ".join(f"{i} × {n}" for i, n in view["ui"]))
        lines.append("Совпадение по времени не доказывает связь RPC с нажатием.")
    if view["events"]:
        lines += ["", "Хронология · секунды от начала наблюдения"]
        lines += [f"+{when:.2f}  {event}" for when, event in view["events"]]
    if view["kiosk"] and not previous:
        guide = details.get("kiosk_guide") or {}
        mode = guide.get("mode")
        lines += ["", f"Киоск v4 · {view.get('elapsed', 0)} с"]
        if details.get("kiosk_version") != 4:
            lines.append("Версия игрового процесса не совпадает. Обновите все файлы и перезапустите проект.")
        if mode in ("Level UP", "Авто"):
            lines.append("Режим · " + mode)
            if guide.get("button"):
                lines.append("Нижняя кнопка · попытка нажатия")
            elif guide.get("sent"):
                lines.append("Нижняя кнопка не найдена · запрос закрытия 87")
            if not guide.get("bound") and not guide.get("confirmed"):
                lines.append("Нет привязки подсказки к месту нажатия 18.")
        elif view["guide"] and details.get("kiosk_version") == 4:
            lines.append("Получен пакет 87, данные подсказки пока не распознаны.")
        packets = (details.get("tutorial_transport") or {}).get("packets", {})
        close = packets.get("kiosk_guide_87") or {}
        delivery = reliability_label(close.get("reliability"))
        if delivery:
            lines.append(f"Закрытие подсказки {KIOSK_GUIDE_INTERFACE} · тип доставки {delivery}")
        if close.get("ack_at"):
            lines.append("Доставка запроса закрытия подтверждена. Закрытие окна проверяется отдельно.")
        elif close.get("transport_at"):
            lines.append("Запрос закрытия передан в сеть, подтверждения доставки нет.")
        elif close.get("queued_at"):
            lines.append("Запрос закрытия в очереди движка.")
        orders = [record for key, record in packets.items() if key.startswith("kiosk_food_")]
        if orders:
            order = orders[-1]
            lines.append("Запрос еды · " + ("доставка подтверждена" if order.get("ack_at") else
                         "передан в сеть" if order.get("transport_at") else "доставка не подтверждена"))
        status = details.get("story_action_status")
        if isinstance(status, str) and status.startswith("Киоск · "):
            lines.append(status[:180])
    return "\n".join(lines)
