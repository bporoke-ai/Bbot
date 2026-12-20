"""Bbot kiosk actions, purchase limits and per-profile duplicate protection."""
import json
import time
from pathlib import Path

from story_kiosk import (FOOD_GUIDE_ID, GUIDE_MENU_WAIT, HINT_BUTTONS, KIOSK_GUIDE_INTERFACE,
                         food_choice, food_dialog_row, hint_button)
from tutorial import skip_label, task_key


def clean(value):
    return task_key(value).strip(" .:!")


def active_dialog(dialog):
    if not isinstance(dialog, dict) or dialog.get("dialog_id") in (None, -1, 65535):
        return False
    return not (dialog.get("dialog_id") == 0 and dialog.get("dialog_style") == 0
                and all(isinstance(dialog.get(k), str) and not dialog[k].strip()
                        for k in ("dialog_title", "dialog_info", "dialog_button1", "dialog_button2")))


def dialog_choice(stage, dialog, food_max_cost=100):
    if not active_dialog(dialog):
        return None
    title = clean(dialog.get("dialog_title"))
    body = str(dialog.get("dialog_info") or "")
    first = clean(dialog.get("dialog_button1"))
    second = clean(dialog.get("dialog_button2"))
    if any(skip_label(x) for x in (title, body, first, second)):
        return None
    style = dialog.get("dialog_style")
    if stage == "kiosk":
        if (title == "еда и голод" and style == 0
                and first in HINT_BUTTONS and not second
                and "инвентар" in clean(body) and "голод" in clean(body)):
            return {"r": 1, "i": ""}
        row = food_dialog_row(title, body, style, first, food_max_cost)
        return {"r": 1, "l": row} if row is not None else None
    return None


class StoryActions:
    kiosk_version = 4

    def __init__(self, config=None):
        self.config = config or {}
        self.stage = None
        self.sent = set()
        self.status = "Ищу киоск рядом со спавном"
        self.answered_dialog = None
        self.order_file = None
        self.trace_food_request = None
        self.kiosk_delivered = None
        self.disconnected = False

    @classmethod
    def load(cls, *, levelup_story=False):
        try:
            config = json.loads(Path(__file__).with_name("story_action_config.json").read_text(encoding="utf-8"))
            if not isinstance(config, dict):
                return cls()
            kiosk = config.get("levelup_kiosk")
            if levelup_story and isinstance(kiosk, dict):
                for key in ("food_max_cost", "food_client_choice"):
                    if key in kiosk:
                        config[key] = kiosk[key]
            return cls(config)
        except (OSError,ValueError):
            return cls()

    def enter(self, stage):
        if self.stage != stage:
            self.stage = stage
            if stage in ("approach", "return_first") and self.order_file is not None:
                self.order_file.unlink(missing_ok=True)

    def disconnect(self):
        self.disconnected = True

    def _once(self, key, action, label, *, dialog_hint=False):
        if key in self.sent:
            return None
        self.sent.add(key) # no repeated purchase even if outcome is uncertain
        channel = "food_hint_dialog" if dialog_hint else key
        if key == "kiosk_guide_reopened":
            channel = "kiosk_guide_close"
        observer = (getattr(self, "analysis", None) if channel in
                    ("food_hint", "food_hint_draw", "food_hint_dialog", "kiosk_guide_close") else None)
        if observer is not None:
            observer.action(channel, "start")
        try:
            if key == "food_buy" and self.order_file is not None:
                # Reserve before handing off to the game. A transport error may
                # otherwise cause a second order on the next manual login.
                try:
                    self.order_file.touch(exist_ok=False)
                except FileExistsError:
                    self.status = "Киоск · ранее уже был запрос, проверьте покупку в игре"
                    return self.status
            result = action()
            if observer is not None:
                observer.action(channel, "fail" if result is False else "ok")
            if key == "food_buy" and result is False and self.order_file is not None:
                self.order_file.unlink(missing_ok=True)
        except Exception as exc:
            if observer is not None:
                observer.action(channel, "fail")
            self.status = label+" · ошибка "+type(exc).__name__+", повтор отключён"
            return self.status
        self.status = label+(" · запрос отклонён, повтор отключён" if result is False
                           else " · запрос отправлен, жду подтверждения")
        return self.status

    def pending_dialog(self, dialog):
        # GetDialog returns the last snapshot even after a successful response.
        return active_dialog(dialog) and dialog != self.answered_dialog

    def tick_dialog(self, api, stage, dialog):
        if self.disconnected or not self.pending_dialog(dialog):
            return None
        self.enter(stage)
        choice = dialog_choice(stage, dialog, self.config.get("food_max_cost", 100))
        if choice is None:
            self.status = "Открыт другой диалог, проверьте «Диалоги»"
            return None
        key = "dialog"
        label = "Ответ в меню «" + str(dialog.get("dialog_title", ""))[:40] + "»"
        if stage == "kiosk":
            if clean(dialog.get("dialog_title")) == "еда и голод":
                key = "food_hint"
            else:
                key, label = "food_buy", "Выбор еды"
        if key in self.sent or api.GetDialog() != dialog:
            return None
        def respond():
            result = api.SendDialogResponse(**choice)
            if result is not False:
                self.answered_dialog = dict(dialog)
            return result
        return self._once(key, respond, label, dialog_hint=(key == "food_hint"))

    def tick_food(self, api, stage, menu):
        if self.disconnected or stage != "kiosk" or not isinstance(menu, list):
            return None
        self.enter(stage)
        choice = food_choice(menu, self.config.get("food_max_cost", 100))
        if choice is None:
            self.status = "Киоск · нет подходящей еды с ID и ценой в пределах лимита"
            return None
        price, item_id, name = choice
        return self._once("food_buy", lambda: self.send_food(api, item_id),
                          f"Киоск · {name}, {price} ₽")

    def send_food(self, api, item_id):
        if self.trace_food_request is not None:
            self.trace_food_request(item_id)
        return api.setbotfood(item_id)

    def tick_kiosk(self, api, run, icons, labels, checkpoint, ready, blocked=False, current=None, draws=None):
        if self.disconnected:
            return None
        self.enter("kiosk")
        before = self.status
        generation = run.generation
        now = time.monotonic()
        dialog = api.GetDialog()
        pending_dialog = self.pending_dialog(dialog)
        hint = run.food_hint
        notice_at = run.food_notice_at
        close_key = "kiosk_guide_reopened" if run.guide_reopened else "kiosk_guide_close"
        guide_pending = run.guide_open and close_key not in self.sent
        food_guide = run.guide_id in (FOOD_GUIDE_ID, str(FOOD_GUIDE_ID))
        button = None
        if (not blocked and not pending_dialog and not run.open and not run.closed
                and not hint and notice_at is None and "food_buy" not in self.sent
                and "food_hint_draw" not in self.sent and not run.guide_close_confirmed
                and (not run.guide_open or food_guide)):
            initial = run.before_guide if run.guide_open and food_guide and run.guide_position else None
            button = hint_button(api, draws, before_guide=initial)
        if (blocked or pending_dialog or run.open or run.closed or hint or guide_pending or button is not None
                or notice_at is not None or "food_buy" in self.sent):
            run.stop(api)
        if generation != run.generation or (current and not current()):
            return None
        if "food_buy" in self.sent:
            if run.buy_at is not None and now - run.buy_at >= 10 and "запрос отправлен" in self.status:
                self.status = "Киоск · задание не сменилось, повтор покупки отключён"
        elif blocked:
            self.status = "Киоск · жду завершения диалога NPC"
        elif pending_dialog:
            self.tick_dialog(api, "kiosk", dialog)
        elif run.open or (not run.closed and notice_at is not None):
            if run.rows is not None:
                self.tick_food(api, "kiosk", run.rows)
            elif now - (run.opened_at if run.open else notice_at) < 3:
                self.status = ("Киоск · меню открыто, жду список блюд" if run.open else
                               "Киоск · игра предложила выбрать еду, жду список")
            else:
                item_id = self.config.get("food_client_choice")
                # The menu may be client-side. Require its open signal or the
                # specific in-game signal to select food after interaction.
                cap = self.config.get("food_max_cost", 100)
                ready_for_choice = run.plain or notice_at is not None
                if (ready_for_choice and not run.unsafe and type(item_id) is int and item_id > 0
                        and (cap is None or (type(cap) is int and cap >= 580))):
                    self._once("food_buy", lambda: self.send_food(api, item_id),
                               f"Киоск · выбор ID {item_id}, цена не передана")
                else:
                    self.status = "Киоск · список блюд не распознан, см. «Интерфейсы»"
        elif run.closed:
            self.status = "Киоск · меню закрыто до выбора еды"
        elif hint and hint == run.food_hint and "food_hint" not in self.sent:
            hint_type, hint_id, button = hint
            self._once("food_hint", lambda: api.send_notification_response(
                notification_type=hint_type, notification_s=hint_id, button=button),
                "Киоск · подсказка «Еда и голод»")
        elif button is not None:
            self._once("food_hint_draw", lambda: api.sendClickTextdraw(button),
                       "Киоск · нижняя кнопка «Еда и голод»")
            run.next_try = now + GUIDE_MENU_WAIT
        elif guide_pending:
            if "food_hint_draw" in self.sent and now < run.next_try:
                self.status = "Киоск · жду меню после нижней кнопки"
            else:
                self._once(close_key, lambda: run.dismiss_guide(api, now),
                           f"Киоск · закрытие подсказки {KIOSK_GUIDE_INTERFACE}, ID {run.guide_id}")
        elif food_guide and (run.guide_close_sent or run.guide_close_confirmed):
            due = None
            if (ready and getattr(run, "version", None) == self.kiosk_version
                    and self.config.get("food_max_cost", 100) is None
                    and self.config.get("food_client_choice") == 8):
                due = run.client_order_at(api, now, current, self.kiosk_delivered)
            if generation != run.generation or (current and not current()):
                return None
            retry = run.retry_menu(api, now, current) if ready and due is None else None
            if due is not None and now < due:
                self.status = "Киоск · точка исчезла, доставка подтверждена, жду список блюд"
            elif due is not None:
                self._once("food_buy", lambda: self.send_food(api, 8),
                           "Киоск · точка исчезла, пробую блюдо ID 8 без списка")
            elif retry:
                self.status = retry
            elif run.menu_retried and not run.retry_accepted:
                self.status = "Киоск · движок не принял повторное нажатие"
            elif run.menu_retried and not ready:
                self.status = "Киоск · после повтора управление заблокировано"
            elif run.menu_retried:
                self.status = ("Киоск · жду меню после повторного нажатия" if now < run.next_try else
                               "Киоск · после повторного нажатия меню не пришло, покупка не отправлена")
            elif now < run.next_try:
                self.status = "Киоск · жду меню после подсказки"
            elif run.menu_packets != run.packets_before_guide:
                self.status = "Киоск · пакет меню получен, жду распознавания"
            elif not ready:
                self.status = "Киоск · жду разблокировки управления для повторного нажатия"
            elif not run.guide_position:
                self.status = "Киоск · после подсказки меню ещё не пришло, место нажатия 18 не подтверждено"
            elif run.unsafe:
                self.status = "Киоск · валюта не подтверждена, покупка отключена"
            elif run.food_hint:
                self.status = "Киоск · остаётся открытым уведомление о еде"
            else:
                self.status = "Киоск · повтор недоступен, жду меню"
        elif food_guide and run.guide_open:
            self.status = "Киоск · движок не отправил закрытие подсказки"
        elif self.sent & {"food_hint", "food_hint_draw"} and now < run.next_try:
            self.status = "Киоск · жду меню после подсказки"
        else:
            self.status = run.approach(api, icons, labels, checkpoint, ready, now, draws=draws)
        if self.sent & {"food_hint", "food_hint_draw"} and run.hint_at is None:
            run.hint_at = now
            run.next_try = max(run.next_try, now + 3)
        if "food_buy" in self.sent and run.buy_at is None:
            run.buy_at = now
        run.status = self.status
        return self.status if before != self.status else None
