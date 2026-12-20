"""Per-character Uncle Slava controller adapted from raksamp's tutorial worker.

The worker serializes event updates and ticks. Bbot owns the food quest end to
end, including any interval when the game hides its HUD.
"""

from collections import deque
import math
import time

import story_dialogs
import story_live
import story_medkit
import story_route
import story_styling
from story_paths import PathFollower
from story_progress import StoryProgress
from story_reference import reference_matches
from story_work import TutorialWork
from tutorial import (
    APPROACH_TASK,
    KIOSK_TASK,
    RETURN_TASK,
    TUTORIAL_HINT_INTERFACE,
    WALK_TASKS,
    normalize,
    parking_interaction_ready,
    parking_map_target,
    slava_interaction_ready,
    slava_map_target,
    slava_marker,
    slava_return_target,
    walk_target,
)


def slava_dialog_allows_interaction(dialog):
    """Accept only the observed empty ID-0/style-0 snapshot for this task."""
    if dialog is None:
        return True
    if not isinstance(dialog, dict):
        return False
    if dialog.get("dialog_id") in (None, -1, 65535):
        return True
    return (
        dialog.get("dialog_id") == 0
        and dialog.get("dialog_style") == 0
        and all(
            isinstance(dialog.get(field), str) and not dialog[field].strip()
            for field in ("dialog_title", "dialog_info", "dialog_button1", "dialog_button2")
        )
    )


class SlavaStory:
    def __init__(self, trace, diagnostics, *, test=False, levelup=False, existing=False):
        self.trace = trace
        self.diagnostics = diagnostics
        self.timeline = deque(maxlen=512) if test else None
        self.levelup = levelup
        self.existing = existing
        self.reset()

    def reset(self):
        self.progress = StoryProgress()
        self.work = TutorialWork()
        self.path = PathFollower()
        self.shop_drive = story_route.FirstShopDrive()
        self.entry = story_route.FirstShopEntry()
        self.medkit = story_medkit.FirstShop()
        self.styling = story_styling.StylingDrive()
        self.drive = story_route.QuestDrive()
        self.walk = story_route.LaterWalk()
        self.previous_point = None
        self.last_task = None
        self.npc_answered = None
        self.interaction_attempted = False
        self.walk_attempted = False
        self.return_wait = False
        self.state = "waiting_checkpoint"
        self.attempts = set()
        self.started = False
        self.kiosk_allowed = not self.levelup
        self._reset_car()

    def _reset_car(self):
        self.rental_answered = None
        self.car_id = None
        self.engine_sent = False
        self.hint = dict(open=False, attempts=0, next_at=0.0, queued=False)

    def record(self, kind, **fields):
        if self.timeline is not None:
            self.timeline.append(
                {"unix_ms": time.time_ns() // 1_000_000, "event": kind, "task": self.progress.task, **fields}
            )

    def quest(self, task):
        key = normalize(task)
        previous = self.progress.task
        if not key:
            return
        self.last_task = task
        restored = self.progress.hidden_at is not None and key == previous
        if key == APPROACH_TASK:
            self.started = True
        if key == KIOSK_TASK and key != previous and self.levelup:
            # A new Level UP profile must approach Slava first. Only a saved
            # character can resume directly from the first live kiosk quest.
            self.kiosk_allowed = previous == APPROACH_TASK or (not previous and self.existing)
            self.started |= self.kiosk_allowed
        self.progress.quest(task)
        self.work.quest(task)
        self.path.quest(task)
        self.medkit.quest(task)
        self.styling.quest(task)
        if self.medkit.inv_closed and (key != previous or restored):
            # Hiding a late quest invalidates the old checkpoints. Re-enable
            # observation on a repeated HUD update without resending actions.
            self.drive.quest(task)
            self.walk.quest(task)
        if key != previous:
            self.trace.append("Задание: " + task)
            # Keep a pending boarding request across an early destination change.
            boarding = (
                story_live.return_car_task(previous)
                and story_styling.is_task(task)
                and self.state in ("car_entry_requested", "car_entry_failed")
            )
            if not boarding:
                self.walk_attempted = False
                self.state = "waiting_checkpoint"
            self.return_wait = self.interaction_attempted = False
            self.npc_answered = None
            self.attempts.clear()
            if not (self._at_first_shop(previous) and self._at_first_shop(task)):
                self.shop_drive.reset()
                self.entry.reset()
            if key == "подойти к парковке автомобилей":
                self._reset_car()
        if self.shop_drive.observe_quest(task):
            self.trace.append("24/7: сервер повторно открыл задание после звонка")
            self.record("shop_call_quest_restored")
        self.record("story_task", reference=reference_matches(task))

    def hide(self, task):
        """Return the task to retain during a known HUD transition, if any."""
        self.progress.hide(time.monotonic())
        self.path.hide()
        if self.drive.active or self.walk.active:
            self.drive.reset()
            self.walk.quest(None)
            return None
        if not self.medkit.inv_closed and self._at_first_shop(task):
            self.shop_drive.hud_hidden = True
            self.trace.append("24/7: HUD закрыт, сохраняем маршрут до указания Славы")
        elif self.styling.active:
            self.trace.append("Стайлинг: HUD закрыт, сохраняем этап до загрузки гаража")
        elif self.medkit.active:
            self.trace.append("24/7: HUD закрыт, сохраняем этап аптечки/выхода")
        elif story_live.return_car_task(task):
            self.trace.append("Ласточка: HUD скрыт, ждём посадку или следующее задание")
        else:
            return None
        return task

    @staticmethod
    def _at_first_shop(task):
        return story_route.first_shop_task(task) or story_route.first_shop_entry_task(task)

    def destination(self, task, point):
        if story_route.first_shop_task(task) and self.shop_drive.observe_destination(point):
            self.trace.append("24/7: сервер назначил новую точку у магазина после звонка")
            self.record("shop_call_destination", position=list(point))

    def checkpoint(self, task, point):
        self.drive.observe("checkpoint", point)
        self.walk.observe(point)
        if point is not None:
            self.record("story_checkpoint", position=point)
            self.destination(task, point)

    def npc_line(self, task, text, duration):
        if story_route.first_shop_task(task) and self.shop_drive.call_answered:
            matched = self.shop_drive.observe_instruction(text, duration, time.monotonic())
            self.record("shop_call_npc_line", continue_drive=matched)
            if matched:
                self.trace.append("24/7: подтверждена реплика Славы, можно продолжить поездку")

    def ui(self, api, task, interface, data, ids):
        """Observe current game UI. The kiosk has a separate, exclusive handler."""
        now = time.monotonic()
        if self.medkit.active:
            self.medkit.ui(interface, data, now, api.getbotinterior())
        self.work.ui(interface, data, now)
        if interface == ids.NOTIFICATION:
            self.path.notification(data, now)
            if data.get("o") == 1:
                self.progress.notification(data.get("i"))
            if (
                self._at_first_shop(task)
                and self.entry.started
                and api.getbotsyncstate() == "onfoot"
                and story_route.valid_position(api.getbotposition())
                and math.dist(api.getbotposition(), story_route.FIRST_SHOP_ENTRANCE) <= 15
                and self.entry.observe_progress(data, now)
            ):
                self.trace.append("24/7: сервер сохранил прогресс у входа")
                self.record("shop_entry_progress_saved", notification_id=data["b"])
        if interface == ids.CALL_NOTIFICATION:
            if self.medkit.inv_closed:
                self.progress.observe_call(data, now)
            if story_route.first_shop_task(task):
                self.shop_drive.observe_call(data)
                if self.shop_drive.call_closed:
                    self.record("shop_call_closed")
        if interface == ids.QUEST_TASK and data.get("o") == 1:
            visible = data.get("mq")
            if story_styling.is_task(visible):
                self.styling.quest(visible)
            if self.shop_drive.line_close_sent and self.shop_drive.observe_quest(visible):
                self.trace.append("24/7: сервер повторно открыл HUD после звонка")
                self.record("shop_call_quest_restored")
        if self.styling.active:
            self.styling.ui(interface, data, now, api.getbotinterior(), api.getbotposition())
        if (
            interface in (ids.CALL_NOTIFICATION, ids.NOTIFICATION)
            and data.get("o") == 1
            and story_live.engine_task(task)
        ):
            source = "ordinary" if interface == ids.NOTIFICATION else "call"
            matched = story_live.engine_notification(task, data, source) is not None
            self.record(
                "engine_notification_seen",
                interface_id=interface,
                notification_type=data.get("t"),
                matched=matched,
            )
        if interface == TUTORIAL_HINT_INTERFACE and (
            normalize(task) == "подойти к парковке автомобилей"
            or story_live.slava_car_task(task)
            or story_live.return_car_task(task)
            or self.hint["open"]
        ):
            update = story_live.vehicle_hint_update(data)
            if update == "open" and not self.hint["open"]:
                self.hint.update(open=True, attempts=0, next_at=now + 2.7, queued=False)
                self.trace.append("Ласточка: открыта подсказка «Посадка в авто» (ID 21)")
                self.record("vehicle_hint_open")
            elif update in ("close", "other") and self.hint["open"]:
                self.hint.update(open=False, attempts=0, next_at=0.0, queued=False)
                self.record("vehicle_hint_end", reason=update)

    def status(self, task):
        if self.progress.task == KIOSK_TASK and not self.kiosk_allowed:
            return "start_required"
        if self.walk_attempted or self.state != "waiting_checkpoint":
            return self.state
        if self.progress.task == KIOSK_TASK:
            return "waiting_checkpoint"
        if story_live.slava_car_task(task) or story_live.return_car_task(task):
            return "car_wait_assignment"
        if story_live.engine_command_task(task):
            return "engine_wait_driver"
        if self.drive.active:
            return "route_wait_checkpoint"
        if self.walk.active:
            return "foot_wait_checkpoint"
        if not self.medkit.inv_closed and self._at_first_shop(task):
            return "shop_drive_wait" if story_route.first_shop_task(task) else "shop_entry_wait"
        if self.styling.active:
            return "styling_wait"
        if normalize(task) in WALK_TASKS:
            return "waiting_checkpoint"
        return "manual_stage" if task else "waiting_quest"

    def tick(
        self,
        api,
        task,
        *,
        frozen,
        icons,
        labels,
        checkpoint,
        race_checkpoint,
        npc,
        npc_keys,
        interact,
        watch_json,
        answered_dialog=None,
    ):
        if self.progress.task == KIOSK_TASK or self.state == "manual_stage" or not api.is_connected():
            return
        if npc:
            signature = npc[:2]
            key = self.progress.npc_key(npc, time.monotonic())
            if key is not None and key in npc_keys and signature != self.npc_answered:
                self.progress.replies.add(signature)
                self.npc_answered = signature
                self.walk_attempted = True
                self.state = "npc_answered"
                try:
                    api.send_npc_dialog_response(key)
                    self.trace.append("Ответ NPC передан движку, ждём продолжения")
                    self.record("story_npc_answer")
                except Exception as exc:
                    self.state = "manual_stage"
                    self.trace.append("Ошибка ответа NPC: " + type(exc).__name__)
                return
        busy = bool(npc or npc_keys)
        if self._advance(api, task, frozen, icons, busy, checkpoint, race_checkpoint, watch_json, answered_dialog):
            return
        if not busy and task:
            self._approach(api, task, frozen, icons, labels, checkpoint, interact, answered_dialog)

    def dialog_clear(self, dialog, answered_dialog=None):
        # PyRakBR's GetDialog returns the last snapshot even after a reply.
        # Include updated_at in equality so a reopened dialog still blocks.
        return (
            slava_dialog_allows_interaction(dialog)
            or isinstance(dialog, dict)
            and dialog in (answered_dialog, self.path.answered_dialog, self.medkit.buy_dialog)
        )

    def _approach(self, api, task, frozen, icons, labels, checkpoint, interact, answered_dialog):
        if (
            self.state not in ("waiting_checkpoint", "walk_started")
            or frozen is not False
            or api.getbotsyncstate() != "onfoot"
            or api.getbottargetposition() is not None
        ):
            return
        dialog = api.GetDialog()
        if not self.dialog_clear(dialog, answered_dialog):
            return
        position = api.getbotposition()
        at_npc = slava_interaction_ready(task, icons, labels, position)
        at_parking = parking_interaction_ready(task, icons, position, self.previous_point)
        if not self.interaction_attempted and (at_npc or at_parking):
            if at_npc and normalize(task) == APPROACH_TASK:
                self.previous_point = tuple(slava_marker(icons, labels, position)[0])
            self.interaction_attempted = self.walk_attempted = True
            self.state = "interaction_requested" if at_npc else "parking_interaction_requested"
            try:
                if at_npc:
                    self.diagnostics.mark("interaction", "requested_at")
                    self.diagnostics.mark("interaction", "connected_at_request", api.is_connected())
                interact("Дядя Слава" if at_npc else "Парковка")
                if at_npc:
                    self.diagnostics.mark("interaction", "api_returned_at")
                    self.trace.append("Дядя Слава: взаимодействие передано движку, ждём NPC")
                else:
                    self.trace.append("Парковка: ждём диалог «Вызов транспорта»")
                    self.record("parking_interaction_requested")
            except Exception as exc:
                self.state = "interaction_failed" if at_npc else "parking_interaction_failed"
                self.trace.append("Ошибка взаимодействия: " + type(exc).__name__)
            return
        if self.walk_attempted:
            return
        source = "Checkpoint"
        if normalize(task) == RETURN_TASK:
            point = slava_return_target(task, icons, labels, position, "onfoot", frozen, self.previous_point)
            source = "MapIcon: возврат к Дяде Славе"
            if (
                point is None
                and self.previous_point is not None
                and checkpoint is not None
                and math.dist(checkpoint[:3], self.previous_point) <= 4
            ):
                point = walk_target(task, checkpoint, position, "onfoot", frozen)
                source = "Checkpoint: возврат к Дяде Славе"
            if point is None and not self.return_wait:
                self.return_wait = True
                self.trace.append(f"Ждём метку Дяди Славы. Меток {len(icons)}, позиция {position}")
                self.record("slava_return_wait", marker_count=len(icons), confirmed_point=self.previous_point)
        else:
            point = walk_target(task, checkpoint, position, "onfoot", frozen)
            if point is None:
                point = slava_map_target(task, icons, labels, position, "onfoot", frozen)
                source = "MapIcon + 3D label"
                if point is None:
                    point = parking_map_target(task, icons, position, "onfoot", frozen, self.previous_point)
                    source = "MapIcon: парковка"
        if point is not None:
            self.walk_attempted = True
            self.state = "walk_started"
            try:
                movement = api.MoveToCoord(*point, mode="walk", stop_on_dialog=True)
                self.trace.append(f"Движение к точке {point} ({source}) запрошено, ID {movement}")
            except Exception as exc:
                self.state = "walk_failed"
                self.trace.append("Ошибка движения: " + type(exc).__name__)

    def _advance(
        self, api, task, frozen, icons, npc_busy, checkpoint, race_checkpoint, watch_json, answered_dialog
    ):
        """Run a dedicated controller first. False hands control to local markers."""
        if self._work_or_call(api, npc_busy):
            return True
        return_car = story_live.return_car_task(task)
        if self.work.open_requested and self.work.dialog is None and task:
            # Do not keep walking while waiting for the cashier's response.
            return True
        if (
            self.path.options
            and not self.medkit.active
            and not self.hint["open"]
            and not npc_busy
            and self.state
            not in ("car_entry_requested", "car_entry_failed", "car_walk_started", "car_seated", "npc_answered")
        ):
            if self._path_step(api, task, frozen, return_car, answered_dialog):
                return True
        if self.drive.active and (api.getbotsyncstate() == "vehicle" or normalize(task) != RETURN_TASK):
            return self._drive_checkpoint(api, frozen, npc_busy)
        if self.medkit.active:
            return self._first_shop_items(api, frozen, icons)
        if self.styling.active:
            sync = api.getbotsyncstate()
            if self.state == "car_entry_requested":
                if sync != "vehicle":
                    return True
                self.record("car_seated", vehicle_id=self.car_id)
            return_car = (
                return_car and sync == "onfoot" and self.styling.index is None
            ) or self.styling.needs_boarding(self.medkit, sync, api.getbotinterior())
            if not return_car:
                return self._styling(api, icons, frozen, npc_busy)
        if not self.medkit.inv_closed and self._at_first_shop(task):
            return self._first_shop(api, task, frozen, npc_busy, icons, checkpoint, race_checkpoint, watch_json)

        car_task = story_live.slava_car_task(task) or return_car
        engine_task = story_live.engine_command_task(task)
        if self.hint["open"] and (car_task or engine_task or normalize(task) == "подойти к парковке автомобилей"):
            if self._vehicle_hint(api, frozen):
                return True
        if engine_task:
            return self._start_engine(api, task, npc_busy)
        if car_task:
            return self._board(api, task, icons, frozen, npc_busy, return_car, answered_dialog)
        if npc_busy:
            return False
        return self._dialog_or_walk(api, task, frozen)

    def _work_or_call(self, api, npc_busy):
        if self.state in ("story_call_failed", "story_hint_failed"):
            return True
        if not npc_busy and (self.work.hint_due is not None or self.work.waiting):
            try:
                state = self.work.hint_tick(api.session, time.monotonic()) or self.work.waiting
            except Exception as exc:
                state = "story_hint_failed"
                self.record("story_hint_failed", error=type(exc).__name__)
            if state != self.state:
                self.record("story_work", state=state)
            self.walk_attempted = True
            self.state = state
            return True
        call_type = None if npc_busy else self.progress.take_call(time.monotonic())
        if call_type is not None:
            self.walk_attempted = True
            try:
                api.send_call_notification_response(call_type)
                self.state = "story_call_answered"
                self.record("story_call_answered")
            except Exception as exc:
                self.state = "story_call_failed"
                self.record("story_call_failed", error=type(exc).__name__)
            return True
        return False

    def _drive_checkpoint(self, api, frozen, npc_busy):
        self.walk_attempted = True
        try:
            state = self.drive.tick(api, frozen, npc_busy)
        except Exception as exc:
            state = "route_failed"
            self.drive.failed = True
            self.record("route_error", error=type(exc).__name__)
        if state != self.state:
            self.state = state
            self.record("route_state", state=state, sent=len(self.drive.sent))
        return True

    def _first_shop_items(self, api, frozen, icons):
        self.walk_attempted = True
        try:
            state, detail = self.medkit.tick(api, api.session, icons, frozen, time.monotonic())
            if self.state != state or getattr(self.medkit, "last_detail", None) != detail:
                self.state = state
                self.medkit.last_detail = detail
                self.trace.append("24/7: " + detail)
                self.record("shop_medkit_stage", state=state, detail=detail)
        except Exception as exc:
            self.medkit.error = type(exc).__name__
            self.state = "shop_med_failed"
            self.trace.append("24/7: ошибка этапа аптечки: " + type(exc).__name__)
        return True

    def _styling(self, api, icons, frozen, npc_busy):
        self.walk_attempted = True
        try:
            state, detail = self.styling.tick(api, api.session, icons, frozen, npc_busy, time.monotonic())
            if self.state != state or self.styling.last_detail != detail:
                self.state = state
                self.styling.last_detail = detail
                self.trace.append("Стайлинг: " + detail)
                self.record(
                    "styling_drive",
                    state=state,
                    detail=detail,
                    index=self.styling.index,
                    lines=self.styling.line_index,
                    paint_sent=self.styling.paint_sent,
                    paint_closed=self.styling.paint_closed,
                    exit_seen=self.styling.exit_seen,
                    after_call_answered=self.styling.after_call_answered,
                    after_lines=self.styling.after_line_index,
                )
        except Exception as exc:
            self.styling.error = type(exc).__name__
            self.state = "styling_failed"
            self.trace.append("Стайлинг: ошибка " + type(exc).__name__)
        return True

    def _first_shop(self, api, task, frozen, npc_busy, icons, checkpoint, race_checkpoint, watch_json):
        if (
            story_route.first_shop_task(task)
            and self.shop_drive.line_close_sent
            and not self.shop_drive.call_quest_restored
            and not self.shop_drive.failed
        ):
            self.walk_attempted = True
            packet = self.diagnostics.snapshot()["packets"].get("shop_call_line_finish", {})
            if packet.get("ack_at") and not self.shop_drive.line_close_ack_reported:
                self.shop_drive.line_close_ack_reported = True
                self.record("shop_call_line_finish_ack", reliability=packet.get("reliability"))
            if self.state != "shop_call_wait_quest":
                self.state = "shop_call_wait_quest"
                self.trace.append("24/7: окончание звонка отправлено; ждём повторное открытие того же задания")
            return True
        # A short drive can finish before Slava's timed line. Keep servicing
        # the call until the game receives the reply and restores the HUD.
        if (
            story_route.first_shop_task(task)
            and self.shop_drive.hud_hidden
            and self.shop_drive.call_line_end is not None
            and not self.shop_drive.line_close_sent
        ):
            return self._drive_shop(api, frozen, npc_busy, icons, watch_json)
        # The recording keeps the driving quest until the actual interior
        # transition. Do not require a separate entry task or a visible icon.
        if story_route.first_shop_entry_task(task) or self.shop_drive.done or self.entry.started:
            return self._enter_shop(api, frozen, npc_busy, icons, task, checkpoint, race_checkpoint, watch_json)
        return self._drive_shop(api, frozen, npc_busy, icons, watch_json)

    def _start_engine(self, api, task, npc_busy):
        self.walk_attempted = True
        if self.engine_sent:
            return True  # Never send /e twice: it can toggle the engine off.
        if api.getbotsyncstate() != "vehicle":
            state, reason = "engine_wait_driver", "ожидается синхронизация водителя"
        elif npc_busy:
            state, reason = "engine_wait_npc", "ожидается закрытие NPC"
        else:
            self.engine_sent = True
            self.state = "engine_start_requested"
            try:
                sent = story_live.execute_engine_command(api, task)
                if not sent:
                    self.state = "engine_start_failed"
                self.trace.append(
                    "Двигатель: команда /e отправлена; ждём смену задания"
                    if sent
                    else "Двигатель: команда /e не отправлена"
                )
                self.record("engine_command", dispatched=sent)
            except Exception as exc:
                self.state = "engine_start_failed"
                self.trace.append("Двигатель: ошибка /e: " + type(exc).__name__)
                self.record("engine_command_error", error=type(exc).__name__)
            return True
        if self.state != state:
            self.state = state
            self.trace.append("Двигатель: " + reason)
            self.record("engine_wait", state=state, reason=reason)
        return True

    def _vehicle_hint(self, api, frozen):
        self.walk_attempted = True
        now = time.monotonic()
        if self.hint["queued"] and now >= self.hint["next_at"] and frozen is not True:
            # Some client-side modals close locally without echoing a server close.
            self.hint.update(open=False, attempts=0, next_at=0.0, queued=False)
            self.trace.append("Ласточка: закрытие подсказки отправлено; персонаж не заморожен")
        else:
            if now >= self.hint["next_at"] and self.hint["attempts"] < 3:
                self.hint["attempts"] += 1
                self.hint["next_at"] = now + 2.7
                try:
                    self.hint["queued"] = story_live.close_vehicle_hint(api.session)
                except Exception as exc:
                    self.hint["queued"] = False
                    self.record("vehicle_hint_close_error", error=type(exc).__name__)
                self.record("vehicle_hint_close", attempt=self.hint["attempts"], queued=self.hint["queued"])
                self.trace.append(f"Ласточка: закрытие подсказки 21, попытка {self.hint['attempts']}/3")
            self.state = (
                "car_hint_failed"
                if self.hint["attempts"] >= 3 and now >= self.hint["next_at"]
                else "car_hint_wait"
            )
            return True
        return False

    def _path_step(self, api, task, frozen, return_car, answered_dialog):
        try:
            dialog = api.GetDialog()
            busy = not (self.dialog_clear(dialog, answered_dialog) or dialog == self.rental_answered)
            if not busy and not self.attempts and self.work.request_menu(api, frozen):
                self.walk_attempted = True
                self.state = "shop_repair_menu_requested"
                self.record("shop_repair_menu_requested")
                return True
            if (return_car or story_live.slava_car_task(task)) and not busy:
                car = story_live.unique_tutorial_car(api.getallvehicles() or {}, api.getbotposition())
                if car and math.dist(api.getbotposition(), car[1]) <= 5:
                    self.path.options = ()
            state = self.path.tick(api, frozen, busy, time.monotonic())
        except Exception as exc:
            state = "route_failed"
            self.path.failed = True
            self.record("route_error", error=type(exc).__name__)
        if state:
            if state != self.state or state == "route_dispatched":
                self.record("route_path", state=state, path=self.path.key, index=self.path.index)
            self.walk_attempted = True
            self.state = state
            return True
        if self.state.startswith("route_") and not self.path.pending:
            self.state = "waiting_checkpoint"
            self.walk_attempted = False
        return False

    def _enter_shop(self, api, frozen, npc_busy, icons, task, checkpoint, race_checkpoint, watch_json):
        self.walk_attempted = True

        def entry_state(state, reason):
            if self.state != state:
                self.state = state
                self.trace.append("24/7: " + reason)
                self.record("shop_entry", state=state, reason=reason)

        try:
            if self.entry.failed:
                return True
            pos = api.getbotposition()
            interior = api.getbotinterior()
            if not self.entry.begin(pos, interior):
                entry_state("shop_entry_wait", "ожидается прибытие к парковке магазина")
                return True
            if self.entry.entered(interior):
                entry_state("shop_entry_inside", "сервер сменил интерьер; ждём новое задание")
                return True
            reply = self.entry.progress_reply(time.monotonic())
            if reply is not None:
                self.entry.progress_sent = True
                watch_json(13, reply, "shop_entry_progress_reply")
                queued = bool(api.session.send_json(13, reply, packet_name="interface_notification_response"))
                self.diagnostics.mark("shop_entry_progress_reply", "queued", queued)
                self.record("shop_entry_progress_reply", queued=queued)
                entry_state(
                    "shop_entry_progress",
                    "уведомление о сохранении прогресса подтверждено"
                    if queued
                    else "не удалось подтвердить уведомление о сохранении прогресса",
                )
                return True
            if frozen is True or npc_busy:
                entry_state("shop_entry_wait", "ожидается доступное управление персонажем")
                return True
            if api.getbotsyncstate() == "vehicle":
                moving = api.getbottargetposition() is not None
                if moving:
                    self.entry.parking_ready(time.monotonic(), True)
                    return True
                parking = story_route.first_shop_parking_marker(icons, pos)
                if (
                    parking is not None
                    and math.dist(pos, parking) > 0.8
                    and self.shop_drive.parking_target != parking
                ):
                    self.shop_drive.parking_target = parking
                    self.entry.parking_ready(time.monotonic(), True)
                    api.MoveToCoord(*parking, mode="vehicle", completion_distance=0.5, stop_on_dialog=True)
                    entry_state("shop_drive_parking", "подъезд к актуальной метке парковки")
                    return True
                if not self.entry.parking_ready(time.monotonic(), False):
                    entry_state("shop_entry_parked", "машина остановлена; пауза перед выходом")
                    return True
                if not self.entry.exit_sent:
                    self.entry.exit_sent = True
                    if not api.setbotvehicle(0):
                        self.entry.failed = "exit_rejected"
                        entry_state("shop_entry_failed", "API отказал в выходе из автомобиля")
                    else:
                        self.entry.exit_at = time.monotonic()
                        entry_state("shop_entry_exit", "запрошен выход из автомобиля")
                return True
            if api.getbotsyncstate() != "onfoot":
                entry_state("shop_entry_wait", "ожидается пешая синхронизация")
                return True
            if api.getbottargetposition() is not None or not self.entry.foot_ready(time.monotonic()):
                return True

            def report_door():
                if not self.entry.door_reported:
                    self.entry.door_reported = True
                    self.record(
                        "shop_door_reached",
                        position=list(pos),
                        interior=interior,
                        sync=api.getbotsyncstate(),
                        frozen=frozen,
                        map_icons=icons.copy(),
                        checkpoint=checkpoint,
                        race_checkpoint=race_checkpoint,
                        call_quest_restored=self.shop_drive.call_quest_restored,
                        progress_seen=self.entry.progress_payload is not None,
                        progress_sent=self.entry.progress_sent,
                        call_transport=self.diagnostics.snapshot()["packets"].get("shop_call_line_finish", {}),
                    )

            point = story_route.first_shop_entry_marker(icons, pos)
            if point is None and (self.shop_drive.done or story_route.first_shop_entry_task(task)):
                # Recorded walk is confined to this exact shop's outdoor entrance.
                # Do not require the GPS icon to be exposed by the engine.
                fallback = self.entry.fallback_point(pos)
                if self.entry.failed:
                    entry_state("shop_entry_failed", "пешая точка записи не достигнута")
                elif fallback is not None:
                    api.MoveToCoord(*fallback, mode="walk", completion_distance=0.5, stop_on_dialog=True)
                    entry_state("shop_entry_fallback", "GPS недоступна; пеший маршрут PCAP")
                    self.record("shop_entry_foot_waypoint", index=self.entry.foot_index + 1, position=fallback)
                elif self.entry.foot_index >= len(story_route.FIRST_SHOP_FOOT_ROUTE):
                    report_door()
                    entry_state("shop_entry_door", "достигнута дверь по PCAP; ждём переход в интерьер")
                else:
                    entry_state("shop_entry_marker", "позиция вне записанного участка входа")
                return True
            if point is None:
                entry_state("shop_entry_marker", "ожидается однозначная GPS-метка входа; пикапы не используются")
                return True
            self.entry.foot_pending = False
            if math.dist(pos, point) <= 1.0:
                report_door()
                entry_state("shop_entry_door", "достигнута GPS-метка; ждём переход в интерьер")
                return True
            if self.entry.walk_point == point:
                entry_state("shop_entry_wait", "движение завершилось вне метки; автоматический повтор отключён")
                return True
            self.entry.walk_point = point
            api.MoveToCoord(*point, mode="walk", completion_distance=0.5, stop_on_dialog=True)
            entry_state("shop_entry_walk", "подход пешком к GPS-метке " + str(point))
        except Exception as exc:
            self.entry.failed = type(exc).__name__
            entry_state("shop_entry_failed", "ошибка входа: " + type(exc).__name__)
        return True

    def _drive_shop(self, api, frozen, npc_busy, icons, watch_json):
        self.walk_attempted = True
        if self.shop_drive.failed:
            return True
        try:
            if self.shop_drive.needs_line_close(time.monotonic()):
                self.shop_drive.line_close_sent = True
                self.diagnostics.mark("shop_call_line_finish", "requested_at")
                queued = story_route.finish_call_line(api.session)
                self.diagnostics.mark("shop_call_line_finish", "queued", queued)
                self.trace.append(
                    "24/7: завершение реплики по PCAP (c=1, reliable=2) "
                    + ("поставлено в очередь" if queued else "не отправлено")
                )
                self.record("shop_call_line_close", queued=queued, action=1, expected_reliability=2)
                if not queued:
                    self.shop_drive.failed = "line_finish_not_queued"
                    self.state = "shop_call_failed"
                    return True
                if not self.shop_drive.call_quest_restored:
                    self.state = "shop_call_wait_quest"
                    return True
            if api.getbotsyncstate() != "vehicle" or frozen is True or npc_busy:
                if self.state != "shop_drive_wait":
                    self.state = "shop_drive_wait"
                    self.trace.append("24/7: ожидание состояния водителя")
                return True
            if self.shop_drive.line_close_sent and not self.shop_drive.line_close_ack_reported:
                packet = self.diagnostics.snapshot()["packets"].get("shop_call_line_finish", {})
                if packet.get("ack_at"):
                    self.shop_drive.line_close_ack_reported = True
                    self.trace.append("24/7: доставка завершения реплики подтверждена")
                    self.record("shop_call_line_finish_ack")
            if self.shop_drive.waiting_call:
                if api.getbottargetposition() is not None:
                    api.StopMoveToCoord(reason="slava_call")
                    self.shop_drive.pending = False
                    return True
                if self.shop_drive.call_type is not None and not self.shop_drive.call_answered:
                    payload = {"t": self.shop_drive.call_type, "b": 1}
                    watch_json(65, payload, "shop_call")
                    self.diagnostics.mark("shop_call", "requested_at")
                    self.shop_drive.call_answered = True
                    queued = api.session.send_json(65, payload, packet_name="interface_call_notification_response")
                    self.diagnostics.mark("shop_call", "queued", bool(queued))
                    self.record(
                        "shop_call_answered", notification_type=self.shop_drive.call_type, queued=bool(queued)
                    )
                    if not queued:
                        self.shop_drive.failed = "call_not_queued"
                        self.state = "shop_call_failed"
                        self.trace.append("24/7: ответ на звонок не принят очередью отправки")
                    else:
                        self.state = "shop_call_answered"
                        self.trace.append("24/7: ответ на звонок поставлен в очередь; ждём ACK")
                elif self.shop_drive.call_answered:
                    packet = self.diagnostics.snapshot()["packets"].get("shop_call", {})
                    if packet.get("ack_at") and not self.shop_drive.call_ack_reported:
                        self.shop_drive.call_ack_reported = True
                        self.state = "shop_call_ack"
                        self.trace.append("24/7: доставка ответа подтверждена; ждём указание сервера")
                        self.record("shop_call_ack")
                elif not self.shop_drive.call_answered and self.state != "shop_call_wait":
                    self.state = "shop_call_wait"
                    self.trace.append("24/7: ожидание звонка Дяди Славы")
                return True
            point = self.shop_drive.next_point(api.getbotposition(), api.getbottargetposition() is not None)
            if self.shop_drive.failed:
                self.state = "shop_drive_failed"
                self.trace.append("24/7: маршрут остановлен — " + self.shop_drive.failed)
                self.record("shop_drive_failed", reason=self.shop_drive.failed)
            elif self.shop_drive.done:
                position = api.getbotposition()
                parking = story_route.first_shop_parking_marker(icons, position)
                if (
                    parking is not None
                    and math.dist(position, parking) > 0.8
                    and self.shop_drive.parking_target != parking
                    and api.getbottargetposition() is None
                ):
                    self.shop_drive.parking_target = parking
                    api.MoveToCoord(*parking, mode="vehicle", completion_distance=0.5, stop_on_dialog=True)
                    self.state = "shop_drive_parking"
                    self.trace.append("24/7: подъезд к GPS-метке парковки " + str(parking))
                    self.record("shop_drive_parking_marker", position=parking)
                elif api.getbottargetposition() is None and self.state != "shop_drive_arrived":
                    self.state = "shop_drive_arrived"
                    self.trace.append("24/7: парковка достигнута; ждём разрешение сервера на вход")
                    self.record("shop_drive_arrived")
            elif point is not None:
                api.MoveToCoord(*point, mode="vehicle", completion_distance=1.5, stop_on_dialog=True)
                self.state = "shop_drive_moving"
                self.trace.append(f"24/7: точка {self.shop_drive.index + 1}/{len(story_route.FIRST_SHOP_ROUTE)}")
                self.record("shop_drive_waypoint", index=self.shop_drive.index, position=point)
        except Exception as exc:
            self.shop_drive.failed = type(exc).__name__
            self.state = "shop_drive_failed"
            self.trace.append("24/7: ошибка движения — " + type(exc).__name__)
            self.record("shop_drive_failed", reason=type(exc).__name__)
        return True

    def _board(self, api, task, icons, frozen, npc_busy, return_car, answered_dialog):
        def car_wait(state, reason):
            self.walk_attempted = True
            if self.state != state:
                self.state = state
                self.trace.append("Ласточка: " + reason)
                self.record("car_wait", state=state, reason=reason)

        if self.state == "car_entry_requested" and api.getbotsyncstate() == "vehicle":
            self.state = "car_seated"
            self.trace.append("Ласточка: синхронизация водителя подтверждена, ждём новое задание")
            self.record("car_seated", vehicle_id=self.car_id)
            return True
        if self.state in ("car_entry_requested", "car_entry_failed", "car_walk_failed", "car_seated"):
            return True
        if npc_busy:
            car_wait("car_wait_npc", "ожидается закрытие диалога NPC")
            return True
        if return_car and api.getbotinterior() != 0:
            car_wait("car_wait_exit", "ожидается выход из интерьера")
            return True
        if api.getbotsyncstate() != "onfoot":
            car_wait("car_wait_sync", "состояние синхронизации: " + str(api.getbotsyncstate()))
            return True
        if frozen is True:
            car_wait("car_wait_unfreeze", "персонаж заморожен сервером")
            return True
        dialog = api.GetDialog()
        if not self.dialog_clear(dialog, answered_dialog) and not story_live.answered_transport_dialog(
            task, dialog, self.rental_answered
        ):
            car_wait(
                "car_wait_dialog",
                "предыдущий диалог ещё открыт; ID "
                + str(dialog.get("dialog_id") if isinstance(dialog, dict) else None),
            )
            return True
        self.walk_attempted = True
        try:
            position = api.getbotposition()
            vehicles = api.getallvehicles() or {}
            candidate = (
                story_live.tutorial_return_vehicle(vehicles, position, icons, self.car_id)
                if return_car
                else story_live.slava_car_candidate(task, vehicles, position)
            )
            if candidate is None:
                reason = (
                    "движок пока не видит машин; " if not vehicles else "нет однозначной машины в радиусе 40 м; "
                )
                if return_car and self.state != "car_wait_assignment":
                    self._record_car_candidates(icons, vehicles, position)
                car_wait("car_wait_assignment", reason + "всего в stream: " + str(len(vehicles)))
                return True
            vid, point = candidate
            if api.getbottargetposition() is not None:
                return True
            if math.dist(position, point) > 5:
                if self.state == "car_walk_started":
                    return True
                api.MoveToCoord(*point, mode="walk", stop_on_dialog=True)
                self.state = "car_walk_started"
                self.trace.append(f"Ласточка: подход к машине ID {vid}")
                self.record("car_approach", vehicle_id=vid, position=point)
            else:
                self.state = "car_entry_requested"
                sent = bool(api.setbotvehicle(vid, seat_id=0))
                if not sent:
                    self.state = "car_entry_failed"
                else:
                    self.car_id = vid
                self.trace.append(
                    f"Ласточка: посадка ID {vid}; "
                    + ("запрос отправлен, ждём новое задание" if sent else "API отказал")
                )
                self.record("car_entry", vehicle_id=vid, dispatched=sent)
        except Exception as exc:
            self.state = "car_entry_failed"
            self.trace.append("Ласточка: ошибка " + type(exc).__name__)
            self.record("car_error", error=type(exc).__name__)
        return True

    def _record_car_candidates(self, icons, vehicles, position):
        # Diagnostic only: do not relax identity or distance checks.
        def diag_dist(a, b):
            return (
                round(math.dist(a, b), 1)
                if story_route.valid_position(a) and story_route.valid_position(b)
                else None
            )

        markers = [
            m["position"]
            for m in icons.values()
            if isinstance(m, dict)
            and m.get("type") == 85
            and m.get("style") == 0
            and story_route.valid_position(m.get("position"))
        ]
        cars = []
        for cid, car in list(vehicles.items())[:5]:
            p = tuple(car.get(k) for k in ("x", "y", "z")) if isinstance(car, dict) else None
            cars.append(
                {
                    "id": cid,
                    "position": p,
                    "bot_m": diag_dist(position, p),
                    "gps_m": [diag_dist(p, m) for m in markers[:5]],
                    "gps_dz": [round(abs(p[2] - m[2]), 1) for m in markers[:5]]
                    if story_route.valid_position(p)
                    else [],
                    "id_match": self.car_id in (None, cid),
                }
            )
        self.trace.append(
            f"Ласточка: диагностика ID аренды={self.car_id}; бот={position}; "
            f"GPS={markers[:5]}; до GPS={[diag_dist(position, m) for m in markers[:5]]}; "
            f"авто={cars}"
        )
        self.record(
            "car_match",
            vehicle_id=self.car_id,
            markers=len(markers),
            vehicles=len(vehicles),
            candidates=cars,
        )

    def _dialog_or_walk(self, api, task, frozen):
        dispatch = story_live.execute
        dialog = api.GetDialog()
        action = story_live.vehicle_dialog_action(task, dialog)
        if action is None:
            # GetDialog caches the previous shop menu until a fresh dialog arrives.
            action = self.work.dialog_action(
                api, task, dialog, self.medkit.buy_dialog, self.progress.context(time.monotonic())
            )
            dispatch = story_dialogs.execute
        if action is None:
            if not self.walk.active:
                return False
            if self.attempts:
                return True
            self.walk_attempted = True
            try:
                state = self.walk.tick(api, frozen, time.monotonic())
            except Exception as exc:
                self.walk.failed = True
                state = "foot_failed"
                self.record("story_foot_error", error=type(exc).__name__)
            if state != self.state:
                self.state = state
                self.record("story_foot_state", state=state, sent=len(self.walk.sent))
            return True
        if action.kind in self.attempts:
            return True  # Never fall through to movement while the same dialog is pending.
        self.attempts.add(action.kind)
        self.walk_attempted = True
        try:
            if action.kind == "transport":
                current_dialog = api.GetDialog()
                self.rental_answered = dict(current_dialog) if isinstance(current_dialog, dict) else None
            sent = dispatch(api, action)
            if sent and action.kind in ("mine_job", "mine_end", "fuel_canister"):
                self.path.answered_dialog = dict(dialog)
                if action.kind == "mine_job":
                    self.path.job_requested = True
            if sent and action.kind in ("fuel_canister", "shop_repair", "mine_job", "mine_end"):
                self.work.report[action.kind + "_requested"] = True
            if self.walk.active:
                self.state = "foot_wait_quest" if sent else "foot_failed"
            if action.kind == "shop_repair" and sent:
                self.medkit.buy_dialog = dict(dialog)
            if action.kind == "transport" and not sent:
                self.rental_answered = None
            self.trace.append(
                "Сюжет: "
                + action.kind
                + (" — вызов API выполнен; ждём смену задания" if sent else " — API отказал")
            )
            self.record("story_action_dispatch", action=action.kind, dispatched=sent)
        except Exception as exc:
            if action.kind == "transport":
                self.rental_answered = None
            if self.walk.active:
                self.state = "foot_failed"
            self.trace.append("Сюжет: ошибка " + type(exc).__name__)
            self.record("story_action_error", action=action.kind, error=type(exc).__name__)
        return True
