"""Local replays of the alternative screens seen in the raksamp Slava story."""
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import rakbot
from story_actions import StoryActions, foreman_answer, fuel_quote, packed_medkit
from story_gps import GPSFeed, LiveGPSDriver
from story_guard import MILESTONES, StoryGuard
from story_interfaces import StoryMenus
from story_kiosk import KioskRun, food_choice
from story_log import format_story_log, receipt_lines
from story_progress import StoryProgress, mine_range, recommended_fuel
from story_routes import RecordedRoute, routes
from story_shop import MEDKIT_COUNTER, SHOP_EXIT, shop_marker
from story_styling import GARAGE, garage_marker
from story_transport import StoryTransport

IDS = SimpleNamespace(NOTIFICATION=13, CALL_NOTIFICATION=65, DIALOG_NPC=114,
                      INVENTORY=33, REWARD=74, CASES=73, SHOP_FOOD=3)
PHONE = dict(o=1, t=7, h="Дядя Слава", b="Ответить")
INVENTORY = dict(o=1, i=0, it=[55, 1, 9, 0, 0, 22, 1, 0, 0, 0])


class Replay(unittest.TestCase):
    def setUp(self):
        patcher = patch("time.monotonic", return_value=0)
        self.clock = patcher.start()
        self.addCleanup(patcher.stop)
        self.api = Mock()
        self.api.session.connected = self.api.session.sync.enabled = True
        self.api.session.send_json.return_value = True
        self.api.session.players.bot.frozen = False
        self.api.GetDialog.return_value = None
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.getbottargetposition.return_value = None
        self.api.getbotinterior.return_value = 1
        self.api.getbotposition.return_value = MEDKIT_COUNTER
        self.api.getallpickups.return_value = {}
        self.menus = StoryMenus()
        self.actions = StoryActions.load(levelup_story=True)

    def receive(self, interface, data):
        self.menus.receive(interface, data, IDS)

    def reply(self, kind):
        prompt = self.menus.next_prompt(0)
        self.assertIsNotNone(prompt)
        self.assertEqual(prompt.kind, kind)
        self.menus.reserve_prompt(prompt)
        prompt.send(self.api)
        self.menus.sent_prompt(prompt)

    def medkit_tick(self):
        menu = self.menus
        items, token = menu.inventory, menu.personal_window
        self.actions.tick_inventory(self.api, menu.stage, items, menu.inventory_open,
                                    personal_window=token, current=lambda: menu.inventory is items
                                    and menu.personal_window is token and menu.stage == "medkit_use")

    def treat(self):
        self.menus.enter("medkit_use")
        self.receive(33, INVENTORY)
        self.medkit_tick()
        self.clock.return_value = 1.8
        self.medkit_tick()
        self.receive(33, {"t": 19})
        self.menus.enter("exit_shop")
        return self.actions.medkit

    @unittest.skipUnless((rakbot.ENGINE / "bot.py").is_file(), "requires cached PyRakBR")
    def test_native_medkit_uses_live_zero_slot_once_with_pinned_api(self):
        with patch.object(sys, "path", [str(rakbot.ENGINE), *sys.path]), patch.dict(sys.modules):
            from samp.api import BotAPI
            session = self.api.session
            session.players.bot.health = 40
            self.api = BotAPI(session)
            self.menus.enter("medkit_use")
            self.receive(33, INVENTORY)
            self.medkit_tick()
            self.clock.return_value = 1.79
            self.medkit_tick()
            session.send_json.assert_not_called()
            self.clock.return_value = 1.8
            self.medkit_tick()
            self.medkit_tick()
            self.assertEqual(self.actions.medkit.before, 40)
            self.assertFalse(self.actions.medkit.notice)
            self.receive(33, dict(t=19))
            self.menus.enter("exit_shop")
            with patch.object(self.api, "getbotsyncstate", return_value="onfoot"), \
                    patch.object(self.api, "getbotinterior", return_value=1):
                for _ in range(2):
                    self.actions.medkit.close_inventory(self.api, self.menus, lambda: True)
            self.assertEqual(session.send_json.call_args_list, [
                call(33, {"ga": 22, "os": 0, "s": 0, "t": 19}, packet_name="interface_medkit_use"),
                call(33, {"t": 16}, packet_name="interface_inventory_close")])

    def test_medkit_cannot_close_trade_or_reopened_inventory(self):
        use = self.treat()
        self.assertTrue(use.needs_close(self.menus))
        use.close_inventory(self.api, self.menus, lambda: False)
        for event in (dict(o=1, i=2), dict(t=17), dict(c=1), INVENTORY):
            self.receive(33, event)
            self.assertFalse(use.needs_close(self.menus))
            use.close_inventory(self.api, self.menus, lambda: True)
        self.api.session.send_json.assert_called_once()
        self.assertTrue(use.waiting_to_close(self.menus))
        self.receive(33, dict(t=16))
        self.assertFalse(use.waiting_to_close(self.menus))

    def test_failed_close_blocks_walking_without_retry_until_user_closes_window(self):
        use = self.treat()
        self.api.session.send_json.return_value = False
        for _ in range(2):
            use.close_inventory(self.api, self.menus, lambda: True)
        self.assertTrue(use.waiting_to_close(self.menus))
        self.assertTrue(use.close_failed)
        self.assertEqual(self.api.session.send_json.call_count, 2)
        self.receive(33, dict(c=1))
        self.assertFalse(use.waiting_to_close(self.menus))

    def test_bad_slots_change_and_movement_during_last_check(self):
        for record in ([22, 1, 256, 0, 0], [22, 1, -1, 0, 0], [22, 0, 1, 0, 0],
                       [22, 1, False, 0, 0], [22, 1, 4, 0, 0, 5, 1, 4, 0, 0]):
            self.assertIsNone(packed_medkit(record))
        self.menus.enter("medkit_use")
        self.receive(33, INVENTORY)
        self.medkit_tick()
        self.clock.return_value = 2
        self.receive(33, dict(INVENTORY, it=[22, 1, 2, 0, 0]))
        self.medkit_tick()
        self.clock.return_value = 4
        self.api.getbothealth.side_effect = lambda: self.receive(33, {"t": 17})
        self.medkit_tick()
        self.api.session.send_json.assert_not_called()
        self.assertIsNone(self.actions.medkit_press)

    def test_rejected_use_is_never_repeated_or_marked_confirmed(self):
        self.api.session.send_json.return_value = False
        self.menus.enter("medkit_use")
        self.receive(33, INVENTORY)
        for t in (0, 2, 10, 20):
            self.clock.return_value = t
            self.medkit_tick()
        self.assertIsNone(self.actions.medkit)
        self.api.session.send_json.assert_called_once()

    def test_counter_command_fallback_after_three_seconds_only_at_first_shop(self):
        for stage in ("medkit_buy", "repair_buy"):
            self.api.sendchat.reset_mock()
            for t in (0, 2.99):
                self.clock.return_value = t
                self.actions.tick_shop(self.api, stage, [], MEDKIT_COUNTER, True)
                self.api.sendchat.assert_not_called()
            for t in (3, 8):
                self.clock.return_value = t
                self.actions.tick_shop(self.api, stage, [], MEDKIT_COUNTER, True)
            if stage == "medkit_buy":
                self.api.sendchat.assert_called_once_with("/buy")
            else:
                self.api.sendchat.assert_not_called()

    def test_exit_retry_refreshes_pickup_and_is_bounded(self):
        self.api.getbotposition.return_value = SHOP_EXIT
        row = dict(model_id=19132, spawn_type=23, **dict(zip("xyz", SHOP_EXIT)))
        for t, ids in ((0, [10]), (1.19, [11]), (1.2, [11, 12]), (1.3, [12]), (5, [13])):
            self.clock.return_value = t
            self.api.getallpickups.return_value = {k: row for k in ids}
            self.actions.tick_shop_exit(self.api, "exit_shop")
        self.assertEqual(self.api.SendPickup.call_args_list, [call(10), call(12)])

    def test_guide_timer_survives_only_expected_task_change(self):
        for first, second, hint, delay in (("medkit_buy", "medkit_use", 22, 2.9),
                                            ("drive_fuel", "refuel", 2, 3),
                                            ("repair_buy", "exit_second_shop", 24, 3)):
            self.clock.return_value = 0
            self.menus.enter(first)
            self.receive(87, dict(o=1, id=hint))
            self.assertTrue(self.menus.waiting_guide)
            self.menus.enter(second)
            self.clock.return_value = delay - .01
            self.receive(87, dict(o=1, id=hint))
            self.assertIsNone(self.menus.next_prompt())
            self.clock.return_value = delay
            self.reply("guide")
            self.assertFalse(self.menus.waiting_guide)
            self.receive(87, dict(o=1, id=hint))
            self.assertIsNone(self.menus.next_prompt())
        self.menus.enter("drive_fuel")
        self.receive(87, dict(o=1, id=2))
        self.receive(87, dict(c=1, id=2))
        self.assertFalse(self.menus.waiting_guide)
        self.receive(87, dict(o=1, id=2))
        self.menus.enter("leave_fuel")
        self.assertFalse(self.menus.waiting_guide)

    def test_captions_at_both_shops_and_mine_do_not_skip_a_task(self):
        guard = StoryGuard()
        aliases = {"enter_first": "Сесть в ласточку дяди Славы", "drive_shop": "Отправьтесь в магазин 24/7",
                   "exit_shop": "Выйти из магазина «24/7»", "drive_style": "Отправьтесь в стайлинг центр",
                   "enter_shop": "Войдите в магазин 24/7", "exit_second_shop": "Выйти из магазина",
                   "enter_second_car": "Сядьте в автомобиль", "deliver_ore": "Сдать руду на пункт"}
        for number, stage in enumerate(MILESTONES, 1):
            guard.observe(aliases.get(stage["id"], stage["task"]))
            if stage["id"] == "drive_shop":
                guard.observe("Войти в магазин 24/7")
                self.assertTrue(guard.first_door)
            self.assertTrue(guard.allowed, stage)
            self.assertEqual(guard.snapshot()["stage"], number)
            self.assertEqual(guard.snapshot()["stage_id"], stage["id"])
        self.assertFalse(guard.snapshot()["completed"])
        guard = StoryGuard()
        guard.observe(MILESTONES[0]["task"])
        guard.observe("Сдайте руду на пункт")
        self.assertIsNotNone(guard.blocked)

    def test_native_kiosk_menu_requires_a_balance_and_enabled_client_choice(self):
        for extra, disabled, expected in ((dict(m=30), False, 32), (dict(m=29), False, None),
                                          (dict(m=True), False, None), (dict(m=100, premium=True), False, None),
                                          (dict(m=500), True, None)):
            run, actions = KioskRun(story=True), StoryActions.load(levelup_story=True)
            if disabled:
                actions.config["food_client_choice"] = None
            self.api.setbotfood.reset_mock()
            self.clock.return_value = 0
            run.receive(dict(o=1, **extra))
            actions.tick_kiosk(self.api, run, {}, [], None, True)
            self.api.setbotfood.assert_not_called()
            self.clock.return_value = 3
            for _ in range(2):
                actions.tick_kiosk(self.api, run, {}, [], None, True)
            self.assertEqual(self.api.setbotfood.call_args_list, [call(expected)] if expected else [])
        tea = dict(name="Чай", id=17, price=30, currency="RUB_GAME")
        self.assertIsNone(food_choice([tea], None))
        self.assertEqual(food_choice([tea], 30, tutorial_tea=True)[1], 17)
        self.assertIsNone(food_choice([tea, dict(tea, id=18)], None, tutorial_tea=True))
        self.assertIsNone(food_choice([dict(tea, donate=True)], None, tutorial_tea=True))

    def test_explicit_engine_button_excludes_command_and_requires_driver(self):
        for interface, prompt in (
                (65, dict(o=1, t=9, h="Двигатель", s="Хотите завести двигатель?", b="Да")),
                (13, dict(o=1, t=7, s=12, b=3, i="Двигатель автомобиля выключен", k="Продолжить"))):
            api = self.api
            transport = StoryTransport()
            transport.car = (42, 5)
            self.menus.enter("start_engine")
            self.receive(interface, prompt)
            self.assertIsNone(self.menus.next_prompt())
            live = self.menus.next_prompt(0, allow_engine=True)
            self.assertEqual(live.kind, "engine")
            api.getbotsyncstate.return_value = "vehicle"
            api.getbotvehicle.return_value = dict(vehicle_id=42, seat_id=1)
            self.assertFalse(transport.answer_engine(api, live))
            api.getbotvehicle.return_value["seat_id"] = 0
            self.assertTrue(transport.answer_engine(api, live))
            self.assertFalse(transport.answer_engine(api, live))
            self.clock.return_value += 6
            self.assertIn("жду задание", transport.first_engine(api, "start_engine"))
            self.assertIsNone(transport.first_engine(api, "drive_shop"))
            self.menus.enter("drive_shop")
        self.api.sendchat.assert_not_called()
        self.api.send_notification_response.assert_called_once_with(c=13, notification_type=7, notification_s=12, button=3)
        self.api.send_call_notification_response.assert_called_once_with(notification_type=9, button=1)

    def test_engine_and_call_replacements_do_not_press_stale_buttons(self):
        self.menus.enter("start_engine")
        engine = dict(o=1, t=9, h="Двигатель", s="Хотите завести двигатель?", b="Да")
        for invalid in (dict(s="Заглушить двигатель?"), dict(b="Нет"), dict(price=10),
                        dict(h="Игрок"), dict(t=True), dict(c=1), dict(s="Двигатель уже работает")):
            self.receive(65, engine)
            self.receive(65, dict(engine, **invalid))
            self.assertIsNone(self.menus.next_prompt(0, allow_engine=True))
        self.receive(65, engine)
        self.clock.return_value = 11
        self.assertIsNone(self.menus.next_prompt(0, allow_engine=True))
        self.menus.enter("drive_arzamas")
        self.receive(65, engine)
        self.assertIsNone(self.menus.next_prompt(0, allow_engine=True))
        self.receive(65, PHONE)
        self.clock.return_value = 21.1
        self.receive(65, PHONE)
        self.assertIsNone(self.menus.slava_call)
        self.assertIsNone(self.menus.next_prompt(0))

    def test_late_call_hidden_hud_has_one_window_and_one_answer(self):
        self.menus.enter("exit_mine")
        self.menus.hide()
        self.clock.return_value = 25
        self.menus.hide()
        self.receive(65, PHONE)
        self.assertIsNone(self.menus.next_prompt(1))
        self.reply("call")
        self.receive(65, dict(c=1))
        self.receive(65, dict(PHONE, t=8))
        self.assertIsNone(self.menus.next_prompt(0))
        self.api.send_call_notification_response.assert_called_once_with(notification_type=7, button=1)
        self.clock.return_value = 31
        self.assertFalse(self.menus.can_reply())
        self.receive(114, dict(o=1, d=1, t="Дядя Слава: Возвращайся."))
        self.clock.return_value = 32
        self.assertIsNone(self.menus.next_prompt(0))
        self.menus.enter("enter_return_car")
        self.receive(65, PHONE)
        self.reply("call")

    def test_late_timed_line_needs_answer_speaker_duration_and_no_buttons(self):
        self.menus.enter("drive_arzamas")
        line = dict(o=1, d=2, t="Дядя Слава: Уже рядом?")
        self.receive(114, line)
        self.assertNotIn("line", self.menus.prompts)
        self.receive(65, PHONE)
        self.reply("call")
        for invalid in (dict(t="Игрок: Привет"), dict(b=["Да"]), dict(c=1), dict(d=True),
                        dict(d=0), dict(d=float("inf")), dict(t="Дядя Слава: Пропустить обучение?")):
            self.receive(114, dict(line, **invalid))
            self.assertNotIn("line", self.menus.prompts)
        self.receive(114, line)
        self.clock.return_value = 1.9
        self.receive(114, line)
        self.assertIsNone(self.menus.next_prompt())
        self.clock.return_value = 2
        self.reply("line")
        self.receive(114, line)
        self.clock.return_value = 6
        self.assertIsNone(self.menus.next_prompt())
        self.api.session.send_json.assert_called_once_with(114, {"c": 1}, packet_name="interface_npc_dialog_response")

    def test_styling_banners_have_independent_deadlines(self):
        self.menus.enter("drive_style")
        for text in ("Цель изменена", "Прогресс сохранён"):
            self.receive(13, dict(o=1, t=3, s=-1, b=0, i=text))
        self.clock.return_value = 2.99
        self.assertIsNone(self.menus.next_prompt())
        self.clock.return_value = 3
        self.reply("notice_goal")
        self.assertIsNone(self.menus.next_prompt())
        self.clock.return_value = 3.5
        self.reply("notice_progress")
        self.assertEqual(self.api.session.send_json.call_args_list,
                         [call(13, {"b": b, "t": 1, "s": -1}, packet_name="interface_notification_response")
                          for b in (1, 0)])

    def test_first_car_without_pin_must_be_unique_and_new(self):
        transport = StoryTransport()
        self.actions.enter("enter_first")
        api = self.api
        api.getbotposition.return_value = (10, 10, 10)
        api.getbotinterior.return_value = 0
        car = dict(vehicle_id=17, model_id=1, x=12, y=10, z=10)
        api.getallvehicles.return_value = {17: car}
        transport.enter(self.actions, api, "enter_first", None, {})
        transport.remember(api)
        transport.enter(self.actions, api, "enter_first", None, {})
        transport.before_call.clear()
        api.getallvehicles.return_value[18] = dict(car, vehicle_id=18)
        transport.enter(self.actions, api, "enter_first", None, {})
        del api.getallvehicles.return_value[18]
        transport.enter(self.actions, api, "enter_first", (23, 10, 10), {})
        transport.enter(self.actions, api, "enter_first", None, {}, current=lambda: False)
        api.setbotvehicle.assert_not_called()
        api.getvehicle.return_value = car
        transport.enter(self.actions, api, "enter_first", None, {})
        api.setbotvehicle.assert_called_once_with(17, seat_id=0)
        self.assertEqual(transport.car, (17, 1))

    def test_garage_marker_retargets_the_recorded_stop_only_when_unique(self):
        route = RecordedRoute()
        api = self.api
        api.getbotsyncstate.return_value = "vehicle"
        api.getbotvehicle.return_value = dict(vehicle_id=17, seat_id=0)
        api.getbotposition.return_value = routes()["drive_style.vehicle"]["points"][-1]
        api.MoveToCoord.return_value = 51
        marker = (GARAGE[0] + 3, GARAGE[1], GARAGE[2])
        self.assertIsNone(garage_marker({1: marker, 2: GARAGE}))
        self.assertEqual(garage_marker({1: marker, 2: MEDKIT_COUNTER}), marker)
        route.tick(api, "drive_style", True, (17, 1))
        api.MoveToCoord.assert_not_called()
        route.tick(api, "drive_style", True, (17, 1), vehicle_target=marker)
        self.assertEqual(api.MoveToCoord.call_args.args, marker)

    def test_dialog_requires_a_fresh_matching_window_and_matching_workplace(self):
        d = dict(dialog_id=0, dialog_style=4, dialog_title="Магазин 24/7",
                 dialog_info="Ремонтный набор\t790 руб", dialog_button1="Купить", dialog_button2="")
        self.menus.enter("medkit_buy")
        self.menus.shown(*d.values())
        self.menus.enter("repair_buy")
        self.assertFalse(self.menus.dialog_ready(self.api, d))
        self.menus.shown(*d.values())
        self.assertFalse(self.menus.dialog_ready(self.api, dict(d, dialog_id=1)))
        self.api.getbotposition.return_value = GARAGE
        self.assertFalse(self.menus.dialog_ready(self.api, d))
        self.api.getbotposition.return_value = MEDKIT_COUNTER
        self.assertTrue(self.menus.dialog_ready(self.api, d))
        self.menus.hide()
        self.clock.return_value = 30.1
        self.assertFalse(self.menus.dialog_ready(self.api, d))

    def test_foreman_uses_button_keys_without_guessing_order(self):
        def answer(stage, key, who="Прораб - Кириллыч"):
            return foreman_answer(stage, (who, "Уже хочешь <font color='#fff'>уволиться</font>? Быстро однако...",
                                         [dict(key=0, text="Остаться"), dict(key=key, text="Уволиться")]))
        self.assertEqual(answer("quit_mine", 11), 11)
        self.assertIsNone(answer("quit_mine", 0))
        self.assertIsNone(answer("uniform", 11))
        self.assertIsNone(answer("quit_mine", 11, who="Игрок"))

    def test_native_fuel_header_is_not_a_quote(self):
        self.assertIsNone(recommended_fuel("Рекомендуемый тип топлива: 95. Заплатить?"))
        self.menus.enter("drive_fuel")
        self.receive(2, dict(o=1, h="Рекомендуемый тип топлива: [color=#ffc700]95[/color]", m=107))
        self.menus.enter("refuel")
        self.assertEqual(self.menus.menu["recommended"], "АИ-95")
        self.assertNotIn("liters", self.menus.menu)
        self.actions.tick_fuel(self.api, "refuel", self.menus.menu, True)
        self.api.pay_story_fuel.assert_not_called()
        self.assertNotIn("fuel_liters", self.menus.progress.receipts)
        quote = dict(self.menus.menu, currency="RUB_GAME", liters=83, unit_price=0, total=0)
        self.assertEqual(fuel_quote(quote, 5000), ("АИ-95", 83, 0))
        for change in (dict(total=18), dict(unit_price=None), dict(total=False), dict(liters=0), dict(donate=True)):
            self.assertIsNone(fuel_quote(dict(quote, **change), 5000))

    def test_mine_range_is_not_timing_input(self):
        data = dict(o=1, g=1, p_title="Раскопка руды", p_start=100, p_max=135, p_max_bar=400)
        for change in (dict(p_start=135), dict(p_max=401), dict(p_max_bar=True), dict(g=True)):
            self.assertIsNone(mine_range(dict(data, **change)))
        self.menus.enter("uniform")
        self.actions.enter("uniform")
        self.actions.sent.add("dialog")
        self.receive(31, dict(o=1, g=2))
        self.assertIsNone(self.menus.menu)
        for event in (data, dict(o=1, g=2)):
            self.receive(31, event)
            controls = self.menus.controls(self.api, self.menus.menu, {})
            self.actions.tick_mine(controls, "uniform", [], None, True)
        self.assertIn("указатель", self.actions.status)
        self.assertEqual(self.menus.progress.receipts["mine_range"], (100, 135, 400))
        self.api.sendClickTextdraw.assert_not_called()
        self.api.session.send_json.assert_not_called()

    def test_receipts_need_a_server_message_in_the_expected_task(self):
        progress = StoryProgress()
        receipt = "~w~Сумма: ~g~~h~0 rub~n~~w~Литров: ~b~111"
        delivery = "Вы доставили руду {ffcc00}16 кг"
        shift = "Ваш рабочий день завершён. Было добыто 16 кг. руды и заработано 475 рублей."
        progress.enter("drive_fuel")
        progress.game_text(receipt)
        progress.message(delivery)
        progress.message(shift)
        self.assertFalse(progress.receipts)
        progress.enter("refuel")
        progress.game_text(receipt.replace("111", "0"))
        self.assertFalse(progress.receipts)
        progress.game_text(receipt.encode("utf8").decode("cp1251"))
        progress.enter("deliver_ore")
        progress.message(delivery)
        progress.enter("exit_mine")
        progress.message(shift)
        self.assertEqual(progress.receipts, dict(fuel_cost=0, fuel_liters=111, ore_delivered_kg=16,
                                                 shift_ore_kg=16, shift_rubles=475))
        progress.enter("approach")
        self.assertFalse(progress.receipts)

    def test_gift_requires_ordered_evidence_and_reports_each_amount_once(self):
        progress = self.menus.progress
        self.menus.enter("gift")
        def notice(text):
            self.receive(13, dict(o=1, i=text, t=3))
        progress.case_result([8])
        notice("Награды получены в 'Добычу'")
        self.assertEqual(progress.gift, dict(stage="prompt"))
        self.receive(73, dict(t=1, cc=[dict(id=13, cot=1)]))
        self.assertEqual(progress.gift, dict(stage="menu"))
        progress.case_result([8])
        notice("Вы получили 123 рублей")
        self.assertEqual(progress.gift, dict(stage="preview"))
        notice("Награды получены в «Добычу»")
        notice("Вы получили 20000 рублей")
        notice("Вы получили 1 рублей")
        notice("Получен 2 уровень!")
        notice("Получено 8 ед. опыта")
        self.assertEqual(progress.gift, dict(stage="notified", rubles=20000, level=2, xp=8))
        log = "\n".join(receipt_lines({"story_gift": progress.gift}, "gift"))
        self.assertIn("20 000 ₽, уровень 2, 8 ед. опыта", log)
        self.menus.enter(None)
        self.assertFalse(progress.gift)

    def test_gift_case_rejects_every_paid_or_ambiguous_ownership_list(self):
        self.menus.enter("gift")
        row = dict(id=19, cot=1, n="Кейс Бомжа")
        for extra in (dict(currency="BC"), dict(premium=True), dict(donate=True), dict(price=199), dict(cost=1),
                      dict(total=1), dict(disabled=True), dict(enabled=False)):
            for msg in (dict(t=1, cc=[dict(row, **extra)]), dict(t=1, cc=[row], **extra)):
                self.receive(73, msg)
                self.actions.tick_case(self.api, "gift", self.menus.cases, [])
        self.receive(73, dict(t=1, cc=[row, dict(row, n="Чужой")]))
        self.actions.tick_case(self.api, "gift", self.menus.cases, [])
        self.api.CaseOpen.assert_not_called()
        self.receive(73, dict(t=1, cc=[row]))
        self.api.CaseOpen.return_value = False
        for ids in ([], [], [33]):
            self.actions.tick_case(self.api, "gift", self.menus.cases, ids)
        self.api.CaseOpen.assert_called_once_with(19, skip_animation=False)
        self.api.CaseCollectReward.assert_not_called()

    def test_only_fresh_short_checkpoints_trigger_fallback_drive(self):
        feed, gps = GPSFeed(), LiveGPSDriver()
        feed.enter("drive_mine")
        pos = (11, 15, 3)

        def tick(checkpoint=None):
            feed.set_checkpoint(checkpoint)
            gps.tick(self.api, "drive_mine", pos, True, feed.snapshot())

        feed.set_icon(1, dict(position=(11, 25, 3), type=85, style=0))
        for target in (None, (41, 15, 3), (11, 20, 8), (False, 9, 3)):
            tick(target)
        self.api.MoveToCoord.assert_not_called()
        target = (11, 25, 3)
        tick(target)
        self.assertEqual(self.api.MoveToCoord.call_args.args, target)
        self.api.getbottargetposition.return_value = target
        tick(target)
        tick(None)
        self.api.StopMoveToCoord.assert_called_once()
        self.api.getbottargetposition.return_value = None
        tick(target)
        self.api.MoveToCoord.assert_called_once()
        feed.enter("enter_mine")
        self.assertIsNone(feed.next_walk())
        feed.set_checkpoint(target)
        self.assertEqual(feed.next_walk(), target)
        feed.walked.add(target)
        self.assertIsNone(feed.next_walk())
        feed.enter("uniform")
        self.assertIsNone(feed.next_walk())

    def test_exit_for_later_walk_needs_a_stable_stop_near_the_marker(self):
        transport = StoryTransport()
        transport.car = (17, 1)
        self.actions.enter("enter_mine")
        self.api.getbotinterior.return_value = 0
        self.api.getbotsyncstate.return_value = "vehicle"
        self.api.getbotvehicle.return_value = dict(vehicle_id=17, seat_id=0)
        for t, target, pos in ((0, None, (0, 0, 0)), (2, (75, 0, 0), (0, 0, 0)),
                               (3, (3, 0, 0), (0, 0, 0)), (4, (3, 0, 0), (2, 0, 0))):
            self.clock.return_value = t
            self.api.getbotposition.return_value = pos
            transport.exit_for_walk(self.actions, self.api, target)
        self.api.setbotvehicle.assert_not_called()
        for t in (5, 6):
            self.clock.return_value = t
            transport.exit_for_walk(self.actions, self.api, (3, 0, 0))
        self.api.setbotvehicle.assert_called_once_with(0)

    def test_first_shop_driver_only_realigns_if_parking_pin_remains(self):
        route, feed = RecordedRoute(), GPSFeed()
        feed.enter("drive_shop")
        api = self.api
        api.getbotsyncstate.return_value = "vehicle"
        api.getbotvehicle.return_value = dict(vehicle_id=17, seat_id=0)
        api.getbotposition.return_value = routes()["drive_shop.vehicle"]["points"][-1]
        api.MoveToCoord.return_value = 34
        marker = (2307.18, -1918.46, 21.0)
        feed.set_icon(1, dict(position=marker, type=85, style=0))
        for t in (0, 1.9):
            self.clock.return_value = t
            route.tick(api, "drive_shop", True, (17, 1), vehicle_target=shop_marker(feed))
        api.MoveToCoord.assert_not_called()
        self.clock.return_value = 2.01
        route.tick(api, "drive_shop", True, (17, 1), vehicle_target=shop_marker(feed))
        self.assertEqual(api.MoveToCoord.call_args.args, marker)
        feed.set_icon(2, dict(position=(2300, -1918, 21), type=85, style=0))
        self.assertIsNone(shop_marker(feed))

    @unittest.skipUnless((rakbot.ENGINE / "bot.py").is_file(), "requires cached PyRakBR")
    def test_pinned_api_black_paint_and_voice_responses(self):
        with patch.object(sys, "path", [str(rakbot.ENGINE), *sys.path]), patch.dict(sys.modules):
            from samp.api import BotAPI
            from samp.interfaces import InterfaceID
            session = self.api.session
            self.api = BotAPI(session)
            self.menus.enter("drive_style")
            garage = self.menus.garage
            garage.progress(dict(o=1, t=3, s=-1, b=0, i="Прогресс сохранён"), GARAGE, True)
            self.menus.receive(28, dict(o=1, m=150), InterfaceID)
            with patch.object(self.api, "getbotinterior", return_value=1), \
                    patch.object(self.api, "getbottargetposition", return_value=None):
                garage.tick(self.api, 2.59, lambda: True)
                session.send_json.assert_not_called()
                garage.tick(self.api, 2.6, lambda: True)
                garage.tick(self.api, 4, lambda: True)
            self.menus.receive(28, dict(o=0), InterfaceID)
            self.clock.return_value = 4
            self.menus.receive(65, PHONE, InterfaceID)
            self.assertIsNone(self.menus.next_prompt(0))
            self.clock.return_value = 5
            self.assertIsNone(self.menus.next_prompt(1))
            self.reply("call")
            self.menus.receive(114, dict(o=1, t="Дядя Слава: Алло! Блин, я же совсем забыл!", d=2), InterfaceID)
            self.clock.return_value = 7
            self.reply("line")
            self.assertEqual(session.send_json.call_args_list, [
                call(28, {"d": "FF000000", "m": 0, "t": 1}, packet_name="interface_tutorial_paint"),
                call(65, {"t": 7, "b": 1}, packet_name="interface_call_notification_response"),
                call(114, {"c": 1}, packet_name="interface_npc_dialog_response")])

    def test_call_close_during_response_keeps_next_line_but_never_leaks_to_another_quest(self):
        self.menus.enter("exit_shop")
        self.receive(65, PHONE)
        prompt = self.menus.next_prompt(0)
        self.menus.reserve_prompt(prompt)
        self.receive(65, dict(c=1))
        self.receive(114, dict(o=1, t="Дядя Слава: Алло! Ну что там, жить будешь?", d=2))
        self.clock.return_value = 2
        self.assertIsNone(self.menus.next_prompt(0))
        self.menus.sent_prompt(prompt)
        self.reply("line")
        self.menus.enter("drive_style")
        self.menus.sent_prompt(prompt)
        self.assertFalse(self.menus.slava_answered)

    def test_native_progress_reply_at_first_shop_has_its_own_delay(self):
        self.menus.enter("drive_shop")
        self.menus.shop_progress = True
        self.receive(13, dict(o=1, t=3, b=0, s=-1, i="Прогресс сохранён"))
        self.clock.return_value = 1.89
        self.assertIsNone(self.menus.next_prompt())
        self.clock.return_value = 1.9
        self.reply("notice_0")
        self.api.session.send_json.assert_called_once_with(13, {"t": 1, "s": -1, "b": 0},
                                                          packet_name="interface_notification_response")

    def test_paint_adapter_rejects_disabled_and_premium_colors(self):
        color = dict(id=23, rgb=[0, 0, 0], price=0)
        menu = dict(open=True, title="Стайлинг центр", currency="RUB_GAME", selected_id=23, total=0, colors=[color])
        for change in (dict(disabled=True), dict(currency="BC"), dict(premium=True), dict(paid=True)):
            self.actions.tick_styling(self.api, "drive_style", dict(menu, **change), True)
            self.actions.tick_styling(self.api, "drive_style", dict(menu, colors=[dict(color, **change)]), True)
        self.api.buy_story_color.assert_not_called()
        self.api.select_story_color.assert_not_called()

    def test_hidden_task_and_receipts_in_log(self):
        log = format_story_log(1, dict(online=True, nick="Test"), dict(
            story_hidden_task="Выйти из шахты", story_progress=dict(stage=25, total=28, stage_id="exit_mine"),
            story_receipts=dict(shift_ore_kg=16, shift_rubles=475)), True)
        self.assertIn("Выйти из шахты", log)
        self.assertIn("16 кг", log)
        self.assertIn("475 ₽", log)
        self.assertNotIn("ещё не получено", log)
