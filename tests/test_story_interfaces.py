"""Offline video and live-event regression cases, no game connection required."""
import json
import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from story_actions import StoryActions, active_dialog, dialog_choice, named_inventory_item
from story_interfaces import StoryMenus
from story_kiosk import COUNTER_ROTATION, GUIDE_CLOSE_PACKET, KioskRun, PATH, START, decode_food_rows, kiosk_target
from tutorial import slava_map_target, slava_interaction_ready
from story_log import format_story_log
from story_guard import MILESTONES, StoryGuard
from transport_diagnostics import TutorialTransportDiagnostics


class Interfaces:
    SHOP_FOOD, INVENTORY, CASES, REWARD = 3, 33, 73, 74


# Synthetic IDs intentionally do not correspond to row numbers.
FOOD = [{"name": name, "price": price, "id": item_id} for name, price, item_id in (
    ("Хот-Дог", 120, 21), ("Чебурек", 230, 15), ("Пирожок", 320, 16),
    ("Сосиска в тесте", 580, 42), ("Кофе", 80, 31), ("Чай", 30, 23))]


def dialog(title, text, primary="Купить", style=2):
    return dict(dialog_id=7, dialog_style=style, dialog_title=title, dialog_info=text,
                dialog_button1=primary, dialog_button2="", updated_at=1)


class KioskTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.GetDialog.return_value = None
        self.api.getbotposition.return_value = START
        self.api.getbotinterior.return_value = 0
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.getbottargetposition.return_value = None
        self.api.getallpickups.return_value = {}
        self.api.MoveToCoord.return_value = 5
        self.actions = StoryActions({"food_max_cost": 580, "food_client_choice": 8})
        self.run_state = KioskRun(START)

    def assert_guide_sent_once(self):
        self.api.session.send_json.assert_called_once_with(87, {"c": 1}, packet_name=GUIDE_CLOSE_PACKET)
        self.api.close_interface.assert_not_called()

    def tick(self, **kw):
        return self.actions.tick_kiosk(self.api, self.run_state, {}, [], None, True, **kw)

    def test_bbot_kiosk_budget(self):
        # The archived configuration permits less than any meal in the video.
        self.actions = StoryActions.load()
        self.run_state.receive({"o": 1, "items": FOOD})
        self.tick()
        self.api.setbotfood.assert_not_called()
        self.run_state.receive({"items": [dict(FOOD[0], price=100)]})
        self.tick()
        self.api.setbotfood.assert_called_once_with(21)

    def test_kiosk_start_requires_fresh_task_and_existing_account(self):
        for existing, first, allowed in ((True, 1, True), (False, 1, False), (True, 4, False)):
            guard = StoryGuard(allow_kiosk_start=existing)
            guard.observe(MILESTONES[first]["task"])
            self.assertEqual(guard.allowed, allowed)
        guard = StoryGuard(allow_kiosk_start=True)
        guard.observe("Неизвестное задание")
        guard.observe(MILESTONES[1]["task"])
        self.assertFalse(guard.allowed)

    def test_no_second_purchase_when_reopening_same_profile(self):
        with TemporaryDirectory() as work:
            pending = Path(work) / "kiosk_order.pending"
            for _ in range(2):
                self.actions = StoryActions({"food_max_cost": 580, "food_client_choice": 8})
                self.actions.order_file = pending
                self.run_state = KioskRun()
                self.run_state.receive({"o": 1, "items": FOOD})
                self.tick()
                self.assertTrue(pending.is_file())
            self.api.setbotfood.assert_called_once_with(42)
            self.actions.enter("return_first")
            self.assertFalse(pending.exists())

    def test_return_when_npc_label_is_offset(self):
        task = "Вернуться к дяде Славе"
        icons = {3: dict(type=85, style=0, position=(5, 6, 0))}
        labels = [dict(text="Дядя Слава", position=(5, 7.46, 0.8))]
        goal = slava_map_target(task, icons, labels, (0, 0, 0), "onfoot", False)
        self.assertTrue(slava_interaction_ready(task, icons, labels, goal))

    def test_recorded_path_and_button(self):
        for pos, target in zip((START, *PATH), PATH):
            self.api.getbotposition.return_value = pos
            self.tick()
            self.assertEqual(self.api.MoveToCoord.call_args.args, target)
        self.api.getbotposition.return_value = PATH[-1]
        with patch("time.monotonic", return_value=2):
            self.tick()
            self.api.pickup_interact.assert_not_called()
            self.api.setbotrotation.assert_called_once_with(COUNTER_ROTATION)
        with patch("time.monotonic", return_value=3):
            self.tick()
        self.api.pickup_interact.assert_called_once_with(18)
        self.api.SendPickup.assert_not_called()

    def test_stale_npc_and_distant_targets(self):
        self.assertEqual(kiosk_target(START, {}, [], {}, START, START), (None, None, None))
        self.assertEqual(kiosk_target((0, 0, 0), {}, [], {}, PATH[-1]), (None, None, None))
        self.run_state = KioskRun()
        self.api.getbotposition.return_value = (0, 0, 0)
        self.tick()
        self.api.MoveToCoord.assert_not_called()
        self.api.pickup_interact.assert_not_called()

    def test_marker_offset_and_ambiguous_pickup(self):
        icons = {3: dict(position=(10, 5, 1.5), type=85, style=0)}
        pickup = dict(x=10.4, y=5, z=0.1, model_id=19132, spawn_type=23)
        position = (10, 5, 0)
        target, key, _ = kiosk_target(position, icons, [], {9: pickup}, None)
        self.assertEqual((target, key), ((10.4, 5, 0.1), 9))
        self.assertIsNone(kiosk_target(position, icons, [], {9: pickup, 10: pickup}, None)[1])

    def test_pickup_with_other_model_and_type_at_quest_icon(self):
        pos = (10, 5, 0)
        icons = {3: dict(position=(10, 5, 0), type=85, style=0)}
        pickup = dict(x=10.4, y=5, z=0.08, model_id=1274, spawn_type=1)
        unrelated = dict(x=10, y=5, z=3.0, model_id=1274, spawn_type=1)
        distant = dict(x=11.2, y=5, z=0.0, model_id=1274, spawn_type=1)
        target, key, _ = kiosk_target(pos, icons, [], {85: pickup, 86: unrelated, 87: distant}, None)
        self.assertEqual((target, key), ((10.4, 5, 0.08), 85))
        target, key, _ = kiosk_target(pos, icons, [], {85: pickup, 86: pickup}, None)
        self.assertEqual((target, key), (pos, None))

    def test_unopened_menu_close_does_not_stop_approach(self):
        self.run_state.receive({"c": 1})
        self.tick()
        self.api.MoveToCoord.assert_called_once()
        self.run_state.receive({"o": 1, "items": FOOD})
        self.tick()
        self.api.setbotfood.assert_called_once_with(42)

    def test_interact_with_server_pickup_id_and_regular_pickup_fallback(self):
        pos = (10, 5, 0)
        checkpoint = (*pos, 2)
        self.api.getbotposition.return_value = pos
        self.api.getallpickups.return_value = {
            409: dict(x=10, y=5, z=0, model_id=19132, spawn_type=23),
            201: dict(x=20, y=5, z=0, model_id=19132, spawn_type=23),
        }
        for now in (1, 2, 6, 10, 14, 18):
            self.run_state.approach(self.api, {}, [], checkpoint, True, now)
        self.assertEqual([call.args for call in self.api.pickup_interact.call_args_list],
                         [(409,), (18,)])
        self.api.SendPickup.assert_called_once_with(409)
        self.assertIn("XYZ", self.run_state.describe())

    def test_enter_pickup_at_its_coordinates_after_click_from_counter(self):
        x, y, z = PATH[-1]
        pickup_position = (x + .4, y, z + .6)
        self.api.getbotposition.return_value = PATH[-1]
        self.api.getallpickups.return_value = {2049: dict(
            x=pickup_position[0], y=pickup_position[1], z=pickup_position[2],
            model_id=19132, spawn_type=23)}
        for now in (1, 2, 5):
            self.run_state.approach(self.api, {}, [], None, True, now)
        self.api.pickup_interact.assert_called_once_with(2049)
        self.api.MoveToCoord.assert_not_called()
        self.api.SendPickup.assert_not_called()
        self.run_state.approach(self.api, {}, [], None, True, 6)
        self.assertEqual([call.args for call in self.api.pickup_interact.call_args_list],
                         [(2049,), (18,)])
        self.api.MoveToCoord.assert_not_called()
        self.api.SendPickup.assert_not_called()
        self.run_state.approach(self.api, {}, [], None, True, 10)
        self.api.MoveToCoord.assert_called_once()
        self.assertEqual(self.api.MoveToCoord.call_args.args, pickup_position)
        self.api.getbotposition.return_value = pickup_position
        for now in (11, 12):
            self.run_state.approach(self.api, {}, [], None, True, now)
        self.api.SendPickup.assert_called_once_with(2049)

    def test_disappearing_pickup_is_not_replaced_by_legacy_id(self):
        pos = (10, 5, 0)
        self.api.getbotposition.return_value = pos
        checkpoint = (*pos, 2)
        self.api.getallpickups.return_value = {2049: dict(x=10, y=5, z=0, model_id=19132, spawn_type=23)}
        for now in (1, 2, 6, 10):
            self.run_state.approach(self.api, {}, [], checkpoint, True, now)
        self.api.getallpickups.return_value = {}
        self.assertIn("2049 больше не видна",
                      self.run_state.approach(self.api, {}, [], checkpoint, True, 14))
        self.assertEqual([call.args for call in self.api.pickup_interact.call_args_list],
                         [(2049,), (18,)])
        self.api.SendPickup.assert_called_once_with(2049)

    def test_food_hint_as_notification_before_menu(self):
        self.run_state.receive_notification(dict(o=1, i="Еда и голод. Следи за голодом через инвентарь",
                                                 t=3, s=141, k="Понятно", b=2))
        self.tick()
        self.tick()
        self.api.send_notification_response.assert_called_once_with(
            notification_type=3, notification_s=141, button=2)
        self.run_state.receive({"o": 1, "items": FOOD})
        self.tick()
        self.api.setbotfood.assert_called_once_with(42)

    def test_guide_interface_is_closed_before_food_request(self):
        self.api.session.send_json.return_value = True
        self.run_state.receive_guide({"o": 1, "id": 29})
        self.tick()
        self.assert_guide_sent_once()
        self.api.setbotfood.assert_not_called()
        self.run_state.receive_guide({"o": 1, "id": 29})
        self.run_state.receive({"o": 1, "items": FOOD})
        self.tick()
        self.assert_guide_sent_once()
        self.api.setbotfood.assert_called_once_with(42)

    def receive_food_guide_after_button(self):
        self.actions.config["food_client_choice"] = 8
        self.run_state.last_button = 18
        self.run_state.last_pickup = 2049
        self.run_state.standing_at = PATH[-1]
        self.api.getbotposition.return_value = PATH[-1]
        self.run_state.requests.update({("interact", 2049), ("interact", 18)})
        with patch("time.monotonic", return_value=0):
            self.run_state.receive_guide({"o": 1, "id": 23})
            self.tick()
        self.assert_guide_sent_once()

    def test_hand_opens_menu_after_closing_guide(self):
        self.api.getbotposition.return_value = PATH[-1]
        with patch("time.monotonic", return_value=10):
            self.tick()
        with patch("time.monotonic", return_value=11):
            self.tick()
            self.run_state.receive_guide({"o": 1, "id": 23})
            self.tick()
        self.assert_guide_sent_once()
        self.api.setbotfood.assert_not_called()
        with patch("time.monotonic", return_value=13):
            self.run_state.receive({"o": 1, "items": FOOD})
            self.tick()
            self.tick()
        self.api.pickup_interact.assert_called_once_with(18)
        self.assert_guide_sent_once()
        self.api.setbotfood.assert_called_once_with(42)

    def test_repeated_guide_does_not_send_a_second_close(self):
        with patch("time.monotonic", return_value=10):
            self.run_state.receive_guide({"o": 1, "id": "23"})
            self.tick()
        with patch("time.monotonic", return_value=13):
            self.run_state.receive_guide({"o": 1, "id": "23"})
            self.tick()
        self.assert_guide_sent_once()
        with patch("time.monotonic", return_value=15):
            self.tick()
            self.tick()
        self.assert_guide_sent_once()
        self.api.setbotfood.assert_not_called()

    def test_food_menu_received_before_worker_tick_takes_priority_over_guide(self):
        with patch("time.monotonic", return_value=10):
            self.run_state.receive_guide({"o": 1, "id": 23})
        with patch("time.monotonic", return_value=16):
            self.run_state.receive({"o": 1, "items": FOOD})
            self.tick()
        self.api.setbotfood.assert_called_once_with(42)
        self.api.session.send_json.assert_not_called()

    def test_disappearing_pickup_after_food_guide_waits_without_another_press(self):
        self.receive_food_guide_after_button()
        self.api.getallpickups.return_value = {}
        with patch("time.monotonic", return_value=5):
            self.tick()
        self.api.pickup_interact.assert_not_called()
        with patch("time.monotonic", return_value=8):
            self.tick()
            self.tick()
        with patch("time.monotonic", return_value=15):
            self.tick()
        self.api.pickup_interact.assert_not_called()
        self.api.setbotfood.assert_not_called()
        self.assert_guide_sent_once()
        self.assertIn("меню ещё не пришло", self.actions.status)

    def test_food_guide_prefers_actual_food_rows(self):
        self.receive_food_guide_after_button()
        self.run_state.receive({"o": 1, "items": FOOD})
        with patch("time.monotonic", return_value=8):
            self.tick()
        self.api.setbotfood.assert_called_once_with(42)
        self.api.pickup_interact.assert_not_called()

    def test_food_guide_without_live_pickup_removal_does_not_authorize_purchase(self):
        self.receive_food_guide_after_button()
        self.api.getallpickups.return_value = {2049: {}}
        with patch("time.monotonic", return_value=8):
            self.tick()
        self.api.setbotfood.assert_not_called()

    def test_food_guide_does_not_restart_movement_while_waiting_for_menu(self):
        self.receive_food_guide_after_button()
        self.api.getbotposition.return_value = (0, 0, 0)
        with patch("time.monotonic", return_value=8):
            self.tick()
        self.api.getbotposition.return_value = PATH[-1]
        with patch("time.monotonic", return_value=9):
            self.tick(current=lambda: False)
        self.api.pickup_interact.assert_not_called()
        self.api.setbotfood.assert_not_called()

    def test_food_guide_does_not_override_purchase_config_or_explicit_close(self):
        self.receive_food_guide_after_button()
        self.actions.config["food_client_choice"] = None
        with patch("time.monotonic", return_value=8):
            self.tick()
        self.actions.config["food_client_choice"] = 8
        self.run_state.receive({"c": 1})
        with patch("time.monotonic", return_value=9):
            self.tick()
        self.api.setbotfood.assert_not_called()

    def test_after_guide_wait_then_repeat_pickup_interaction_once(self):
        pos = (10, 5, 0)
        self.api.getbotposition.return_value = pos
        checkpoint = (*pos, 2)
        self.api.getallpickups.return_value = {2049: dict(x=10, y=5, z=0, model_id=19132, spawn_type=23)}
        self.run_state.approach(self.api, {}, [], checkpoint, True, 1)
        self.run_state.approach(self.api, {}, [], checkpoint, True, 2)
        self.run_state.receive_guide({"o": 1, "id": 29})
        with patch("time.monotonic", return_value=3):
            self.actions.tick_kiosk(self.api, self.run_state, {}, [], checkpoint, False)
        self.assert_guide_sent_once()
        with patch("time.monotonic", return_value=5):
            self.actions.tick_kiosk(self.api, self.run_state, {}, [], checkpoint, True)
        self.api.pickup_interact.assert_called_once_with(2049)
        for now in (6, 7, 8, 9):
            with patch("time.monotonic", return_value=now):
                self.actions.tick_kiosk(self.api, self.run_state, {}, [], checkpoint, True)
        self.assertEqual([call.args for call in self.api.pickup_interact.call_args_list],
                         [(2049,), (2049,)])
        self.assert_guide_sent_once()
        self.api.SendPickup.assert_not_called()
        self.api.setbotfood.assert_not_called()

    def test_no_guide_action_on_invalid_or_previously_closed_popup(self):
        for data in ({"o": 1}, {"o": 1, "id": True}, {"o": 1, "id": {}}, {"c": 1}):
            self.run_state.receive_guide(data)
            self.tick(blocked=True)
            self.tick()
        self.run_state.receive_guide({"o": 1, "id": 111})
        self.run_state.receive_guide({"c": 1})
        self.tick()
        self.api.session.send_json.assert_not_called()

    def test_late_live_pickup_after_unanswered_button(self):
        pos = (10, 5, 0)
        self.api.getbotposition.return_value = pos
        checkpoint = (*pos, 2)
        for now in (1, 2, 6, 10):
            self.run_state.approach(self.api, {}, [], checkpoint, True, now)
        self.api.pickup_interact.assert_called_once_with(18)
        self.api.getallpickups.return_value = {112: dict(x=10, y=5, z=0, model_id=19132, spawn_type=23)}
        self.run_state.approach(self.api, {}, [], checkpoint, True, 11)
        self.assertEqual([call.args for call in self.api.pickup_interact.call_args_list],
                         [(18,), (112,)])

    def test_food_hint_does_not_consume_food_purchase(self):
        self.api.GetDialog.return_value = dialog("Еда и голод", "Следи за голодом через инвентарь",
                                                 "Понятно", style=0)
        self.tick()
        self.api.SendDialogResponse.assert_called_once_with(r=1, i="")
        self.run_state.receive({"o": 1, "items": FOOD})
        self.tick()
        self.api.setbotfood.assert_called_once_with(42)

    def test_open_then_delayed_rows_during_freeze(self):
        with patch("time.monotonic", return_value=2):
            self.run_state.receive({"o": 1})
            self.tick()
            self.api.setbotfood.assert_not_called()
            self.run_state.receive({"data": {"items": FOOD}})
            self.actions.tick_kiosk(self.api, self.run_state, {}, [], None, False)
            self.run_state.receive({"o": 1, "items": FOOD})
            self.tick()
        self.api.setbotfood.assert_called_once_with(42)

    def test_list_only_food_interface_with_grounded_item_ids(self):
        body = json.dumps(FOOD, ensure_ascii=False).encode("utf-8")
        payload = struct.pack("<HI", 3, len(body)) + body
        self.assertIsNone(decode_food_rows(payload[:-1]))
        self.assertEqual(decode_food_rows(payload), FOOD)
        self.run_state.receive({"items": decode_food_rows(payload)})
        self.tick()
        self.api.setbotfood.assert_called_once_with(42)

    def test_notice_from_video_can_replace_missing_open_signal(self):
        self.actions.config["food_client_choice"] = 8
        notice = "Выберите, что покушать в местном ларьке."
        with patch("time.monotonic", return_value=2):
            self.run_state.receive_food_notice(notice)
            self.assertIsNone(self.run_state.food_notice_at)
            self.run_state.requests.add(("interact", 18))
            self.run_state.receive_food_notice("Цель изменена")
            self.assertIsNone(self.run_state.food_notice_at)
            self.run_state.receive_food_notice(notice)
            self.tick()
        self.api.setbotfood.assert_not_called()
        with patch("time.monotonic", return_value=6):
            self.tick()
            self.tick()
        self.api.setbotfood.assert_called_once_with(8)
        self.assertEqual(self.run_state.menu_events, 0)

    def test_notice_does_not_override_closed_menu_or_choice_setting(self):
        self.run_state.requests.add(("interact", 18))
        self.run_state.receive({"o": 1})
        self.run_state.receive({"c": 1})
        self.run_state.receive_food_notice("Выберите что покушать в местном ларьке")
        self.assertIsNone(self.run_state.food_notice_at)
        self.tick()
        self.run_state = KioskRun()
        self.run_state.requests.add(("interact", 18))
        self.actions.config["food_client_choice"] = None
        with patch("time.monotonic", return_value=2):
            self.run_state.receive_food_notice("Выберите что покушать в местном ларьке")
        with patch("time.monotonic", return_value=6):
            self.tick()
        self.api.setbotfood.assert_not_called()

    def test_open_only_uses_explicit_client_setting_after_delay(self):
        self.actions.config["food_client_choice"] = 87
        with patch("time.monotonic", return_value=1):
            self.run_state.receive({"o": 1})
            self.tick()
            self.api.setbotfood.assert_not_called()
        with patch("time.monotonic", return_value=5):
            self.tick()
            self.tick()
        self.api.setbotfood.assert_called_once_with(87)

    def test_client_choice_off_or_cap_lowered(self):
        for opt in ({"food_client_choice": None}, {"food_max_cost": 50}):
            self.actions = StoryActions({"food_max_cost": 580, "food_client_choice": 8})
            self.actions.config.update(opt)
            self.run_state.receive({"o": 1})
            self.run_state.opened_at -= 5
            self.tick()
        self.api.setbotfood.assert_not_called()

    def test_close_clears_delayed_rows_and_blocks_retry(self):
        for page in ({"o": 1, "items": FOOD}, {"c": 1}, {"items": FOOD}):
            self.run_state.receive(page)
        self.tick()
        self.api.setbotfood.assert_not_called()
        self.api.pickup_interact.assert_not_called()

    def test_reject_foreign_currency_bad_payload_and_no_real_meal(self):
        for body in ({"items": FOOD, "currency": "BC"}, {"items": FOOD[4:]}, {"items": "broken"},
                     {"items": [dict(FOOD[0], price=581)]}, {"items": [FOOD[0], FOOD[0]]},
                     {"items": [dict(FOOD[0], disabled=True)]}, {"price": 0}):
            self.run_state = KioskRun()
            self.run_state.receive(dict(body, o=1))
            self.run_state.opened_at -= 10
            self.tick()
        self.api.setbotfood.assert_not_called()

    def test_non_game_currency_applies_to_later_pages(self):
        self.run_state.receive({"o": 1, "currency": "BC"})
        self.run_state.receive({"items": FOOD})
        self.tick()
        self.api.setbotfood.assert_not_called()

    def test_cheapest_meal_when_preferred_item_missing(self):
        self.run_state.receive({"o": 1, "menu": {"products": [
            {"title": "Хот-Дог", "cost": "120 ₽", "item_id": 77}, *FOOD[1:3], *FOOD[4:]]}})
        self.tick()
        self.api.setbotfood.assert_called_once_with(77)

    def test_failed_or_uncertain_purchase_not_repeated(self):
        self.api.setbotfood.side_effect = TimeoutError()
        self.run_state.receive({"o": 1, "items": FOOD})
        self.tick()
        self.tick()
        self.api.setbotfood.assert_called_once_with(42)
        self.assertIn("TimeoutError", self.actions.status)

    def test_closed_or_changed_while_stopping(self):
        self.run_state.receive({"o": 1, "items": FOOD})
        self.run_state.move_id = 17
        self.api.StopMoveToCoord.side_effect = lambda **kw: self.run_state.receive({"c": 1})
        self.tick()
        self.api.StopMoveToCoord.assert_called_once_with(movement_id=17)
        self.run_state.receive({"o": 1, "items": FOOD})
        self.tick(current=lambda: False)
        self.api.setbotfood.assert_not_called()

    def test_dialog_header_and_json_share_purchase_guard(self):
        rows = ["Название\tЦена"] + [f"{i['name']}\t{i['price']} руб" for i in FOOD]
        self.api.GetDialog.return_value = dialog("Меню ларька", "\r\n".join(rows), style=5)
        self.tick()
        self.api.SendDialogResponse.assert_called_once_with(r=1, l=3)
        self.run_state.receive({"o": 1, "items": FOOD})
        self.tick()
        self.api.setbotfood.assert_not_called()

    def test_log_separates_missing_window_from_missing_rows(self):
        details = {"story_progress": {"stage_id": "kiosk", "stage": 2, "total": 28}}
        def render():
            return format_story_log(1, {"online": True}, dict(details, story_kiosk=self.run_state.describe()), True)
        self.assertIn("меню еды пока не получено", render())
        self.run_state.receive({"o": 1})
        self.assertIn("меню открыто без списка блюд", render())
        self.run_state.receive({"items": FOOD})
        self.assertIn("строк в меню 6", render())

    def test_status_explains_which_step_failed(self):
        self.run_state.receive({"o": 1, "items": []})
        self.tick()
        details = {"story_action_status": self.actions.status, "story_progress": {"stage": 2, "total": 28}}
        out = format_story_log(1, {"online": True}, details, True, compact=True)
        self.assertIn("2/28", out)
        self.assertIn("пределах лимита", out)
        self.assertNotIn("интерфейса: kiosk", out)

    def test_delivery_is_separate_from_menu(self):
        diagnostics = TutorialTransportDiagnostics()
        protocol = Mock()
        protocol.pending_acks = {5}
        diagnostics.attach(protocol, {})
        diagnostics.watch(b"pickup", "kiosk_pickup_2049")
        protocol.on_send_packet(b"datagram", {"entries": [
            {"original_payload": b"pickup", "message_number": 5, "reliability": 2}]})
        protocol._remove_pending(5)
        details = {"story_progress": {"stage_id": "kiosk", "stage": 2, "total": 28},
                   "kiosk_menu_events": [0, 0], "tutorial_transport": diagnostics.snapshot()}
        text = format_story_log(1, {"online": True}, details, True)
        self.assertIn("Вход в точку ID 2049 · доставка подтверждена", text)
        self.assertIn("Пакетов меню от игры · 0", text)

    def test_food_choice_is_traced_before_engine_send(self):
        order = Mock()
        order.attach_mock(self.api.setbotfood, "send")
        self.actions.trace_food_request = order.trace
        self.run_state.receive({"o": 1, "items": FOOD})
        self.tick()
        self.assertEqual([c[0] for c in order.mock_calls], ["trace", "send"])


class OtherMenus(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.getbottargetposition.return_value = None
        self.actions = StoryActions()
        self.menus = StoryMenus()
        self.buttons = {10: ("Чёрный", True), 20: ("Купить", True), 30: ("Оплатить", True),
                        40: ("Ударить", True)}
        self.api.gettextdraw.side_effect = lambda i: dict(text=self.buttons[i][0], selectable=self.buttons[i][1])

    def feed(self, stage, data):
        self.menus.enter(stage)
        self.menus.receive(999, data, Interfaces)
        return self.menus.controls(self.api, self.menus.menu, self.buttons)

    def test_no_phantom_dialog_and_no_stale_answer(self):
        self.assertFalse(active_dialog(dict(dialog("", "", "", 0), dialog_id=0)))
        self.assertTrue(active_dialog(dict(dialog("Другое", "", "", 0), dialog_id=0)))
        d = dialog("Магазин 24/7", "1. Ремонтный набор\t300 руб")
        self.api.GetDialog.return_value = d
        self.actions.tick_dialog(self.api, "repair_buy", d)
        self.assertFalse(self.actions.pending_dialog(d))
        self.assertTrue(self.actions.pending_dialog(dict(d, updated_at=2)))

    def test_shop_only_at_named_counter(self):
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.getbotinterior.return_value = 1
        self.api.session.connected = self.api.session.sync.enabled = True
        self.api.session.players.bot.frozen = False
        label = dict(text="Список\nтоваров\n{00FFFF}Введите /buy", position=(5, 5, 1))
        for pos in [(0, 0, 0), (5, 5, 0), (5, 5, 0)]:
            self.api.getbotposition.return_value = pos
            self.actions.tick_shop(self.api, "repair_buy", [label], pos, True)
        self.api.MoveToCoord.assert_called_once()
        self.api.session.sync.send_player_sync.assert_called_once_with()
        self.api.sendchat.assert_called_once_with("/buy")

    def test_inventory_quantity_and_no_ambiguous_slot(self):
        item = {"name": "Ремонтный набор (1 ед.)", "ga": 55, "s": 2}
        self.assertEqual(named_inventory_item([item], "ремонтный набор", None), (55, 2))
        self.assertIsNone(named_inventory_item([item, item], "ремонтный набор", None))

    def test_shop_and_case_do_not_accept_premium_currency(self):
        d = dialog("Магазин 24/7", "6. Ремонтный набор\t799 BC")
        self.assertIsNone(dialog_choice("repair_buy", d))
        self.actions.tick_case(self.api, "gift", [dict(case_id=89, count=1, name="Кейс Бомжа", price=100)], [])
        self.api.CaseOpen.assert_not_called()

    def test_two_reward_dialogs_are_independent(self):
        for info in ("Вы получили награду за прохождение этапа обучения: Кейс «Бомжа»",
                     "Вы получили награду за прохождение обучения: 20.000 рублей"):
            d = dialog("Награда", info, "Отлично", 0)
            self.api.GetDialog.return_value = d
            self.actions.tick_dialog(self.api, "gift", d)
        self.assertEqual(self.api.SendDialogResponse.call_count, 2)

    def test_only_named_owned_case_once_and_collect_once(self):
        self.menus.enter("gift")
        self.menus.receive(73, {"t": 1, "cc": [{"id": 13, "cot": 1, "n": "Кейс Бомжа"}]}, Interfaces)
        for prizes in ([], [], [18], [18]):
            self.actions.tick_case(self.api, "gift", self.menus.cases, prizes)
        self.api.CaseOpen.assert_called_once_with(13, skip_animation=False)
        self.api.CaseCollectReward.assert_called_once_with([18])

    def test_claim_only_exact_owned_reward(self):
        rewards = [dict(id=13, name='Кейс "Бомжа"'), dict(id=14, name="Другой приз")]
        self.api.get_rewards.return_value = rewards
        for _ in range(2):
            self.actions.tick_reward(self.api, "gift", rewards)
        self.api.take_reward.assert_called_once_with(reward_id=13)

    def test_free_black_then_purchase_after_refresh(self):
        color = dict(rgb=[0, 0, 0], price=0, id=1, textdraw_id=10)
        api = self.feed("drive_style", dict(o=1, title="Стайлинг центр", colors=[color],
                                           currency="RUB_GAME", buy=dict(textdraw_id=20)))
        self.actions.tick_styling(api, "drive_style", self.menus.menu, True)
        api = self.feed("drive_style", dict(selected_id=1, total=0))
        self.actions.tick_styling(api, "drive_style", self.menus.menu, True)
        self.assertEqual([c.args[0] for c in self.api.sendClickTextdraw.call_args_list], [10, 20])

    def test_fuel_requires_live_total_and_current_control(self):
        api = self.feed("refuel", dict(o=1, title="Заправка", currency="RUB_GAME", recommended=95,
                                       selected=95, liters=112, unit_price=25, total=2800, pay=dict(textdraw_id=30)))
        old = self.menus.menu
        new = self.feed("refuel", dict(liters=111))
        self.actions.tick_fuel(api, "refuel", old, True)
        self.actions.tick_fuel(new, "refuel", self.menus.menu, True)
        self.api.sendClickTextdraw.assert_not_called()
        new = self.feed("refuel", dict(total=2775))
        self.actions.tick_fuel(new, "refuel", self.menus.menu, True)
        self.api.sendClickTextdraw.assert_called_once_with(30)

    def test_close_and_task_change_expire_menus(self):
        self.feed("refuel", dict(o=1, title="Заправка"))
        self.feed("refuel", dict(c=1))
        self.assertIsNone(self.menus.menu)
        self.feed("drive_style", dict(o=1, title="Стайлинг центр"))
        self.menus.enter("refuel")
        self.assertIsNone(self.menus.menu)

    def test_fuel_menu_before_task_preserved_until_close_or_replacement(self):
        offer = dict(title="Заправка", open=True, currency="RUB_GAME", recommended=95,
                     selected=95, liters=112, unit_price=25, total=2800, pay=dict(textdraw_id=30))
        for update in ({"c": 1}, {"menu": {"open": False}}, {"menu": {"open": True, "title": "АЗС"}},
                       {"liters": 111}, {"premium": True}, {"currency": "BC"}, {"menu": None}):
            self.feed("drive_fuel", {"menu": offer})
            self.feed("drive_fuel", update)
            self.menus.enter("refuel")
            menu = self.menus.menu
            controls = self.menus.controls(self.api, menu, self.buttons)
            self.actions.tick_fuel(controls, "refuel", menu, True)
            self.api.sendClickTextdraw.assert_not_called()
        old = self.feed("drive_fuel", {"menu": offer})
        self.actions.tick_fuel(old, "drive_fuel", self.menus.menu, True)
        self.menus.enter("refuel")
        self.assertFalse(old.current())
        self.api.sendClickTextdraw.assert_not_called()
        controls = self.menus.controls(self.api, self.menus.menu, self.buttons)
        for _ in range(2):
            self.actions.tick_fuel(controls, "refuel", self.menus.menu, True)
        self.api.sendClickTextdraw.assert_called_once_with(30)

    def test_mine_progress_and_one_live_click_per_round(self):
        d = dialog("Работа шахтера", "Вы хотите устроиться на работу шахтера?", "Да", 0)
        d["dialog_button2"] = "Нет"
        self.api.GetDialog.return_value = d
        self.actions.tick_dialog(self.api, "uniform", d)
        api = self.feed("uniform", dict(o=1, title="Раскопка руды", progress=45))
        self.actions.tick_mine(api, "uniform", [], (0, 0, 0), False)
        self.assertIn("45%", self.actions.status)
        api = self.feed("uniform", dict(phase="timing", round_id=1, green_start=.4, green_end=.6,
                                       pointer=.5, press=dict(textdraw_id=40)))
        for _ in range(2):
            self.actions.tick_mine(api, "uniform", [], (0, 0, 0), False)
        self.api.sendClickTextdraw.assert_called_once_with(40)


if __name__ == "__main__":
    unittest.main()
