"""Offline checks for the first 24/7 from raksamp and its Bbot integration."""
import sys
import unittest
from unittest.mock import Mock, call, patch

import rakbot
from story_medkit import (BUY, USE, EXIT, CASHIER, DOOR, COUNTER_WALK, EXIT_WALK, LINES,
                          FirstShop, exit_pickup, marker_near, medkit_row, medkit_slot)

SHOP = dict(dialog_id=0, dialog_style=2, dialog_title="{0099FF}Магазин 24/7",
            dialog_button1="Купить", dialog_button2="", dialog_info="1. Телефон\n2. Аптечка")
HINT = dict(o=1, id=22)
OWN = dict(o=1, i=0, it=[58, 1, 9, 0, 0, 22, 1, 0, 0, 0])
NOTICE = dict(o=1, t=3, i="Вы использовали аптечку. Здоровье пополнено на 60 единиц.")
PICKUP = dict(model_id=19132, spawn_type=23, **dict(zip("xyz", DOOR)))
PHONE = dict(o=1, h="Дядя Слава", b="Ответить", t=7)
CLOSE = call(33, {"t": 16}, packet_name="interface_inventory_close")
ANSWER = call(65, {"b": 1, "t": 7}, packet_name="interface_call_notification_response")
LINE = call(114, {"c": 1}, packet_name="interface_npc_dialog_response")


def use(slot):
    return call(33, {"ga": 22, "os": slot, "s": slot, "t": 19}, packet_name="interface_medkit_use")


class FirstShopTests(unittest.TestCase):
    def setUp(self):
        self.shop = FirstShop()
        self.api = Mock()
        self.session = self.api.session
        self.session.send_json.return_value = True
        self.api.is_connected.return_value = True
        self.api.getbotinterior.return_value = 1
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.getbotposition.return_value = COUNTER_WALK
        self.api.getbottargetposition.return_value = None
        self.api.getallpickups.return_value = {}
        self.api.GetDialog.return_value = None
        self.api.getbothealth.return_value = 50
        self.shop.quest(BUY)

    def tick(self, now, *, icons=None, frozen=False, **kw):
        return self.shop.tick(self.api, self.session, icons or {}, frozen, now, **kw)

    def inventory(self):
        self.shop.quest(USE)
        self.tick(0)
        self.shop.ui(33, OWN, 1, 1)

    def test_unique_product_in_reference_and_priced_lists(self):
        self.assertEqual(medkit_row(SHOP), 1)
        for price in ("300", "300 руб", "300 руб.", "300 ₽", "300 р."):
            text = "Имя\tЦена\r\n1. Телефон\t500\r\n{00FF00}4) Аптечка\t{00CC00}" + price
            self.assertEqual(medkit_row(dict(SHOP, dialog_style=5, dialog_info=text)), 1)
        for row in ("Аптечка 3000 руб", "Аптечка 300 BC", "Аптечка 0", "Аптечка 300 руб + 100",
                    "Аптечка премиум", "Аптечка\nАптечка", "Аптечка 300\nАптечка 400", "Мини-аптечка"):
            self.assertIsNone(medkit_row(dict(SHOP, dialog_info=row)), row)
        for change in (dict(dialog_id=-1), dict(dialog_id=65535), dict(dialog_title="Другой магазин"),
                       dict(dialog_button1="Оплатить"), dict(dialog_button2="Пропустить обучение"),
                       dict(dialog_style=0), dict(premium=True), dict(currency="BC")):
            self.assertIsNone(medkit_row(dict(SHOP, **change)), change)

    def test_approach_then_buy_once_without_counter_pickup(self):
        self.api.getbotposition.return_value = (1545.65, 416.5, 1001.03)
        self.api.getallpickups.return_value = {32: dict(PICKUP, model_id=1314)}
        self.tick(0)
        self.tick(1)
        self.api.MoveToCoord.assert_called_once_with(*COUNTER_WALK, mode="walk", completion_distance=0.325,
                                                    stop_on_dialog=True)
        self.api.sendchat.assert_not_called()
        self.api.getbotposition.return_value = COUNTER_WALK
        self.tick(1.1)
        self.tick(8)
        self.api.sendchat.assert_called_once_with("/buy")
        self.api.SendPickup.assert_not_called()
        self.api.GetDialog.return_value = SHOP
        self.tick(9)
        self.shop.quest(BUY)
        self.tick(12)
        self.api.SendDialogResponse.assert_called_once_with(r=1, l=1)

    def test_live_cashier_marker_and_exterior_gate(self):
        marker = dict(type=85, style=0, position=CASHIER)
        self.assertEqual(marker_near({4: marker}, CASHIER), CASHIER)
        self.assertIsNone(marker_near({4: marker, 5: dict(marker, position=COUNTER_WALK)}, CASHIER))
        for bad in (dict(marker, type=0), dict(marker, style=1), dict(marker, position=(0, 0, 0))):
            self.assertIsNone(marker_near({4: bad}, CASHIER))
        self.api.getbotposition.return_value = CASHIER
        self.api.getbotinterior.return_value = 0
        self.tick(0, icons={4: marker})
        self.api.getbotinterior.return_value = 1
        self.tick(1, icons={4: marker}, frozen=True)
        self.api.getbotsyncstate.return_value = "vehicle"
        self.tick(2, icons={4: marker})
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.sendchat.assert_not_called()
        self.tick(3, icons={4: marker})
        self.api.sendchat.assert_called_once_with("/buy")

    def test_dialog_already_open_or_replaced_before_selection(self):
        other = dict(SHOP, dialog_id=88, dialog_title="Предложение")
        self.api.GetDialog.side_effect = [SHOP, other, other, SHOP, SHOP]
        self.tick(0)
        self.tick(1)
        self.api.SendDialogResponse.assert_not_called()
        self.tick(2)
        self.api.SendDialogResponse.assert_called_once_with(r=1, l=1)
        self.api.sendchat.assert_not_called()

    def test_fresh_copy_of_same_product_list_is_rechecked_at_second_shop(self):
        from story_actions import StoryActions
        from story_interfaces import StoryMenus

        products = dict(SHOP, dialog_info="1. Аптечка\t300 руб\n2. Ремонтный набор\t790 руб")
        self.api.GetDialog.return_value = dict(products, updated_at=1)
        self.tick(1)
        actions = StoryActions()
        actions.answered_dialog = self.shop.buy_dialog
        menus = StoryMenus()
        menus.enter("repair_buy")
        self.assertFalse(actions.pending_dialog(self.api.GetDialog()))
        fresh = dict(products, updated_at=2)
        self.api.GetDialog.return_value = fresh
        self.api.getbotposition.return_value = CASHIER
        self.assertFalse(menus.dialog_ready(self.api, fresh))
        menus.shown(products["dialog_id"], products["dialog_style"], products["dialog_title"],
                    products["dialog_info"], products["dialog_button1"], products["dialog_button2"])
        self.assertTrue(menus.dialog_ready(self.api, fresh))
        actions.tick_dialog(self.api, menus.stage, fresh)
        self.assertEqual(self.api.SendDialogResponse.call_args_list, [call(r=1, l=0), call(r=1, l=1)])

    def test_hint_timed_from_first_open_even_if_task_advances(self):
        self.shop.ui(87, HINT, 0, 1)
        self.shop.quest(USE)
        self.shop.ui(87, HINT, 2, 1)
        self.tick(2.89)
        self.session.send_json.assert_not_called()
        self.api.open_inventory.assert_not_called()
        self.tick(2.9)
        self.shop.ui(87, HINT, 3, 1)
        self.tick(3)
        self.tick(9)
        self.session.send_json.assert_called_once_with(87, {"c": 1}, packet_name="interface_medkit_hint_close")
        self.api.open_inventory.assert_called_once_with()

    def test_closed_or_replaced_hint_is_not_confirmed(self):
        for change in (dict(c=1), dict(o=0), dict(o=1, id=24)):
            self.shop.ui(87, HINT, 0, 1)
            self.shop.ui(87, change, 2, 1)
            self.tick(8)
        self.session.send_json.assert_not_called()

    def test_complete_personal_snapshot_and_unique_real_slot_required(self):
        self.assertEqual(medkit_slot(OWN), 0)
        self.assertEqual(medkit_slot(dict(o=1, it=[22, 3, 255, 1, 0])), 255)
        self.assertEqual(medkit_slot(dict(o=1, it=[22, 1, 4, None, ""])), 4)
        for data in (None, {}, dict(it=OWN["it"]), dict(OWN, o=True), dict(OWN, i=2),
                     dict(OWN, i=False), dict(OWN, t=17), dict(OWN, t=23), dict(OWN, c=1)):
            self.assertIsNone(medkit_slot(data), data)
        for items in ([], [22, 1, 4], [22, 1, 256, 0, 0], [22, 1, -1, 0, 0], [22, 0, 7, 0, 0],
                      [22, 1, False, 0, 0], [22, True, 7, 0, 0], [22, 1, 3, 0, 0] * 2,
                      OWN["it"] + [22, 1, 4, 0, 0], OWN["it"] + [2, 1, 0, 0, 0],
                      [dict(name="Аптечка", ga=22, s=7)], ["22", 1, 3, 0, 0]):
            self.assertIsNone(medkit_slot(dict(OWN, it=items)), items)

    def test_no_preset_slot_or_retry_while_waiting_for_inventory(self):
        self.shop.ui(33, OWN, 0, 1)  # pre-quest snapshot
        self.shop.quest(USE)
        for now in (1, 5, 30):
            self.tick(now)
        self.api.open_inventory.assert_called_once_with()
        self.session.send_json.assert_not_called()
        self.shop.ui(33, dict(OWN, it=[22, 1, 6, 0, 0]), 40, 1)
        self.tick(45)
        self.assertEqual(self.session.send_json.call_args_list, [use(6)])
        self.api.inventory_action.assert_not_called()

    def test_delay_from_receipt_duplicate_snapshot_does_not_restart_it(self):
        self.inventory()
        self.shop.ui(33, OWN, 2.5, 1)
        self.tick(2.79)
        self.session.send_json.assert_not_called()
        self.tick(2.8)
        self.shop.quest(USE)
        self.shop.ui(33, OWN, 3, 1)
        self.tick(10)
        self.api.open_inventory.assert_called_once_with()
        self.assertEqual(self.session.send_json.call_args_list, [use(0)])
        self.api.inventory_action.assert_not_called()
        self.assertEqual(self.shop.phase, "use")

    def test_slot_change_waits_for_current_snapshot(self):
        self.inventory()
        self.shop.ui(33, dict(OWN, it=[22, 1, 8, 0, 0]), 2, 1)
        self.tick(3)
        self.session.send_json.assert_not_called()
        self.tick(3.8)
        self.assertEqual(self.session.send_json.call_args_list, [use(8)])

    def test_trade_close_or_partial_update_invalidates_pending_slot(self):
        self.inventory()
        for data in (dict(t=16), dict(t=34), dict(c=1), dict(o=0), dict(open=False), dict(t=17),
                     dict(o=1, i=1), dict(t=23), dict(t=19), dict(t=18), dict(it=[]), dict(o=1)):
            self.shop.ui(33, OWN, 1, 1)
            self.shop.ui(33, data, 2, 1)
            self.tick(4)
            self.assertIsNone(self.shop.slot, data)
        self.session.send_json.assert_not_called()
        self.api.open_inventory.assert_called_once_with()

    def test_does_not_open_inventory_over_trade(self):
        self.shop.quest(USE)
        self.shop.ui(33, dict(t=17), 1, 1)
        self.tick(2)
        self.api.open_inventory.assert_not_called()
        self.shop.ui(33, dict(t=34), 3, 1)
        self.tick(4)
        self.api.open_inventory.assert_called_once_with()

    def test_reentrant_close_or_move_during_health_read(self):
        self.inventory()
        self.api.getbothealth.side_effect = lambda: self.shop.ui(33, {"t": 23}, 3, 1)
        self.tick(3)
        self.shop.ui(33, OWN, 4, 1)
        self.api.getbothealth.side_effect = lambda: self.shop.ui(33, {"c": 1}, 6, 1)
        self.tick(6)
        self.session.send_json.assert_not_called()

    def test_last_read_cannot_use_item_after_a_new_dialog_or_position_change(self):
        self.inventory()
        self.api.getbothealth.side_effect = lambda: setattr(self.api.GetDialog, "return_value", SHOP)
        self.tick(3)
        self.api.GetDialog.return_value = None
        self.api.getbothealth.side_effect = lambda: setattr(self.api.getbotinterior, "return_value", 0)
        self.tick(4)
        self.session.send_json.assert_not_called()

    def test_sender_exception_is_terminal_even_if_delivery_is_uncertain(self):
        self.inventory()
        self.session.send_json.side_effect = ConnectionError("offline transport")
        for now in (3, 10, 30):
            self.assertEqual(self.tick(now)[0], "shop_med_failed")
        self.assertEqual(self.session.send_json.call_args_list, [use(0)])
        self.assertIn("ConnectionError", self.shop.describe())
        self.assertNotIn("запрос отправлен", self.shop.describe())

    def test_manual_control_disconnect_and_task_change_prevent_use(self):
        self.inventory()
        self.tick(3, current=lambda: False)
        self.api.is_connected.return_value = False
        self.tick(4)
        self.api.is_connected.return_value = True
        self.tick(6)
        self.shop.ui(33, OWN, 7, 1)
        self.shop.quest("Сесть в автомобиль")
        self.tick(10)
        self.assertFalse(self.shop.active)
        self.session.send_json.assert_not_called()

    def test_failed_use_is_never_retried_or_reported_as_healing(self):
        self.inventory()
        self.session.send_json.return_value = False
        for now in (3, 5, 12):
            self.assertEqual(self.tick(now)[0], "shop_med_failed")
        self.assertEqual(self.session.send_json.call_args_list, [use(0)])
        self.assertIn("Не удалось", self.shop.describe())
        self.assertFalse(self.shop.notice)

    def test_telemetry_never_changes_hp_or_advances_quest(self):
        self.inventory()
        self.tick(3)
        self.api.getbothealth.return_value = 100
        for change in (dict(t=2), dict(c=1), dict(k="Да"), dict(i="Лечение доступно")):
            self.shop.ui(13, dict(NOTICE, **change), 4, 1)
            self.assertFalse(self.shop.notice)
        self.shop.ui(13, NOTICE, 5, 1)
        self.tick(6)
        self.assertIn("HP 50 → 100", self.shop.describe())
        self.assertIn("сервер подтвердил", self.shop.describe())
        self.assertEqual(self.shop.phase, "use")
        self.api.setbothealth.assert_not_called()
        self.api.MoveToCoord.assert_not_called()
        self.assertEqual(self.session.send_json.call_args_list, [use(0)])

    def test_no_second_use_after_game_already_announced_healing(self):
        self.inventory()
        self.shop.ui(13, NOTICE, 1.1, 1)
        self.tick(3)
        self.session.send_json.assert_not_called()

    def test_same_inventory_closed_once_then_walk_immediately_when_unfrozen(self):
        self.inventory()
        self.tick(3)
        self.shop.ui(33, {"t": 19}, 3, 1)
        self.shop.quest("Выйти из магазина «24/7»")
        self.tick(3.1)
        self.tick(3.2, frozen=True)
        self.api.MoveToCoord.assert_not_called()
        self.tick(3.3)
        self.tick(3.4)
        self.assertEqual(self.session.send_json.call_args_list, [use(0), CLOSE])
        self.api.MoveToCoord.assert_called_once_with(*EXIT_WALK, mode="walk", completion_distance=0.4,
                                                    stop_on_dialog=True)
        self.api.SendPickup.assert_not_called()

    def test_never_close_trade_or_reopened_inventory(self):
        self.inventory()
        self.tick(3)
        self.shop.quest(EXIT)
        for event in (dict(o=1, i=2), dict(t=17), dict(c=1), OWN):
            self.shop.ui(33, event, 4, 1)
            self.tick(5)
        self.assertEqual(self.session.send_json.call_args_list, [use(0)])

    def test_failed_close_stops_the_walk_and_is_not_retried(self):
        self.inventory()
        self.tick(3)
        self.shop.quest(EXIT)
        self.session.send_json.return_value = False
        for now in (4, 6, 10):
            self.assertEqual(self.tick(now)[0], "shop_med_failed")
        self.assertEqual(self.session.send_json.call_args_list, [use(0), CLOSE])
        self.api.MoveToCoord.assert_not_called()

    def test_exit_uses_only_the_current_door_with_two_bounded_attempts(self):
        self.shop.quest(EXIT)
        self.assertEqual(exit_pickup({91: PICKUP}), (91, DOOR))
        for wrong in ({}, {1: PICKUP, 2: PICKUP}, {1: dict(PICKUP, model_id=1314)},
                      {1: dict(PICKUP, spawn_type=0)}, {1: dict(PICKUP, x=10)}, {False: PICKUP},
                      {1: dict(PICKUP, pickup_id=99)}):
            self.assertIsNone(exit_pickup(wrong))
        self.api.getallpickups.return_value = {8: PICKUP}
        self.tick(0)
        self.api.MoveToCoord.assert_called_once_with(*DOOR, mode="walk", completion_distance=0.5,
                                                    stop_on_dialog=True)
        self.api.SendPickup.assert_not_called()
        self.api.getbotposition.return_value = DOOR
        for t, ids in ((1, [10]), (2.19, [11]), (2.2, [11, 12]), (2.3, [12]), (5, [13])):
            self.api.getallpickups.return_value = {pid: PICKUP for pid in ids}
            self.tick(t)
        self.assertEqual(self.api.SendPickup.call_args_list, [call(10), call(12)])

    def test_only_current_slava_call_outside_the_shop(self):
        self.shop.quest(EXIT)
        self.shop.ui(65, PHONE, 0, 1)
        self.api.getbotinterior.return_value = 0
        self.tick(1)
        for change in (dict(t=False), dict(t=256), dict(h="Другой игрок"), dict(b="Купить"), dict(c=1)):
            self.shop.ui(65, dict(PHONE, **change), 1, 0)
            self.tick(2)
        self.shop.ui(65, PHONE, 3, 0)
        self.tick(4, can_reply=False)
        self.tick(14)
        self.shop.ui(65, dict(c=1), 15, 0)
        self.tick(16)
        self.session.send_json.assert_not_called()
        self.shop.ui(65, PHONE, 17, 0)
        self.tick(18)
        self.shop.ui(65, PHONE, 19, 0)
        self.tick(20)
        self.assertEqual(self.session.send_json.call_args_list, [ANSWER])

    def test_all_three_lines_use_live_durations_in_order_then_release_control(self):
        self.shop.quest(EXIT)
        self.api.getbotinterior.return_value = 0
        self.shop.ui(65, PHONE, 0, 0)
        self.tick(0)
        for text, delay in ((LINES[1], 2), (LINES[0], True), (LINES[0], float("nan")), (LINES[0], 61)):
            self.shop.ui(114, dict(o=1, t=text, d=delay), 1, 0)
            self.assertIsNone(self.shop.line_due)
        self.shop.ui(114, dict(o=1, t=LINES[0], d=1), 1, 0)
        self.shop.ui(114, dict(c=1), 1.5, 0)
        self.tick(2)
        self.assertEqual(self.session.send_json.call_args_list, [ANSWER])
        for index, line in enumerate(LINES):
            start, duration = 3 + 6 * index, index + 1
            data = dict(o=1, t=line, d=duration)
            self.shop.ui(114, data, start, 0)
            self.shop.ui(114, data, start + 0.1, 0)
            self.tick(start + duration - 0.01)
            self.assertEqual(self.shop.line_index, index)
            self.tick(start + duration)
            self.assertEqual(self.shop.line_index, index + 1)
        self.assertEqual(self.session.send_json.call_args_list, [ANSWER, LINE, LINE, LINE])
        self.shop.quest("Сесть в автомобиль")
        self.assertFalse(self.shop.active)

    @unittest.skipUnless((rakbot.ENGINE / "bot.py").is_file(), "requires cached PyRakBR")
    def test_pinned_api_real_commands_and_zero_slot_with_offline_sender(self):
        with patch.object(sys, "path", [str(rakbot.ENGINE), *sys.path]), patch.dict(sys.modules):
            from samp.api import BotAPI
            from samp.session import SampSession
            from samp.interfaces import build_json_packet
            session = self.session
            session.connected = session.is_connected.return_value = True
            player = session.players.bot
            player.health = 40
            player.interior = 1
            player.sync_state = "onfoot"
            player.get_position.return_value = COUNTER_WALK
            player.get_target_position.return_value = None
            session.chat.get_last_dialog.return_value = None
            session.send_json.side_effect = lambda *a, **kw: SampSession.send_json(session, *a, **kw)
            self.api = BotAPI(session)
            with patch.object(self.api, "sendchat", wraps=self.api.sendchat) as chat:
                self.tick(0)
                session.chat.get_last_dialog.return_value = SHOP
                self.tick(1)
                self.shop.quest(USE)
                self.tick(2)
                self.tick(3)
                self.assertEqual(chat.call_args_list, [call("/buy"), call("/inv")])
            self.shop.ui(33, OWN, 4, 1)
            self.tick(5.79)
            selection = call(10, {"r": 1, "i": "2. Аптечка", "l": 1}, packet_name="interface_dialog_menu_select")
            self.assertEqual(session.send_json.call_args_list, [selection])
            self.tick(5.8)
            self.shop.ui(33, {"t": 19}, 6, 1)
            self.shop.quest(EXIT)
            self.tick(6)
            self.assertEqual(session.send_json.call_args_list, [selection, use(0), CLOSE])
            self.assertEqual(session._sender.send.call_args_list[-2:], [
                call(build_json_packet(33, response.args[1]), **response.kwargs) for response in (use(0), CLOSE)])
            self.assertEqual(player.health, 40)
            self.assertEqual(self.shop.hp_before, 40)
