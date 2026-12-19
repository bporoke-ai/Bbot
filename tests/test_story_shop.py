import unittest
from unittest.mock import Mock, patch

from story_actions import StoryActions, dialog_choice, named_inventory_item
from story_gps import GPSFeed
from story_guard import MILESTONES, StoryGuard
from story_log import format_story_log
from story_routes import RecordedRoute, routes
from story_shop import ShopVisit, counter_pickup, shop_marker
from story_transport import StoryTransport


class ShopTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.INVENTORY_ITEM_ACTIONS = {18: "delete_item", 19: "use_item"}
        self.api.session.connected = True
        self.api.session.sync.enabled = True
        self.api.session.players.bot.frozen = False
        self.api.GetDialog.return_value = None
        self.api.getbotinterior.return_value = 0
        self.api.getbottargetposition.return_value = None
        self.api.getallpickups.return_value = {}
        self.visit = ShopVisit("drive_shop")
        self.door = self.visit.door
        self.api.getbotposition.return_value = self.door
        self.transport = StoryTransport()
        self.transport.car = (23, 1)
        self.api.getbotsyncstate.return_value = "vehicle"
        self.api.getbotvehicle.return_value = {"vehicle_id": 23, "seat_id": 0}

    def test_driver_confirmation_then_one_command_across_tasks(self):
        engine = self.transport.first_engine
        self.api.getbotsyncstate.return_value = "onfoot"
        self.assertIn("посадки", engine(self.api, "enter_first"))
        self.api.getbotsyncstate.return_value = "vehicle"
        self.api.getbotvehicle.return_value["vehicle_id"] = 42
        self.assertIn("ID", engine(self.api, "enter_first"))
        self.api.getbotvehicle.return_value.update(vehicle_id=23, seat_id=1)
        self.assertIn("водителя", engine(self.api, "drive_shop"))
        self.api.sendchat.assert_not_called()
        self.api.getbotvehicle.return_value["seat_id"] = 0
        with patch("time.monotonic", return_value=10) as clock:
            self.assertIn("жду", engine(self.api, "enter_first"))
            self.api.sendchat.assert_not_called()
            clock.return_value = 11.99
            self.assertIn("жду", engine(self.api, "drive_shop"))
            self.api.sendchat.assert_not_called()
            clock.return_value = 12
            self.assertIn("отправлена", engine(self.api, "drive_shop"))
            self.api.sendchat.assert_called_once_with("/e")
            self.assertIn("жду", engine(self.api, "drive_shop"))
            clock.return_value = 13
            self.assertIsNone(engine(self.api, "drive_shop"))
            self.assertIsNone(engine(self.api, "drive_style"))
        self.api.sendchat.assert_called_once_with("/e")

    def test_recorded_engine_prompt_requires_driver_and_next_task(self):
        engine = self.transport.first_engine
        with patch("time.monotonic", return_value=0) as clock:
            engine(self.api, "enter_first")
            clock.return_value = 1
            engine(self.api, "start_engine")
            clock.return_value = 5.52
            engine(self.api, "start_engine")
            self.api.sendchat.assert_not_called()
            clock.return_value = 5.54
            engine(self.api, "start_engine")
            clock.return_value = 10
            self.assertIn("жду задание", engine(self.api, "start_engine"))
            self.assertIsNone(engine(self.api, "drive_shop"))
        self.api.sendchat.assert_called_once_with("/e")

    def test_two_new_tasks_are_scoped_to_their_predecessors(self):
        guard = StoryGuard()
        guard.observe("Заведите двигатель автомобиля")
        self.assertFalse(guard.allowed)
        for index, stage in enumerate(MILESTONES):
            guard.observe(stage["task"])
            self.assertTrue(guard.allowed)
            self.assertEqual(guard.snapshot()["stage_id"], stage["id"])
            if index in (4, 8):
                task, expected = (("Заведите двигатель автомобиля", "start_engine") if index == 4
                                  else ("Сесть в автомобиль", "enter_style_car"))
                for _ in range(2):
                    guard.observe(task)
                    self.assertEqual(guard.snapshot()["stage_id"], expected)
                    self.assertTrue(guard.allowed)

    def test_recorded_stop_door_and_counter(self):
        leg = routes()["drive_shop.vehicle"]
        self.assertEqual(leg["part"], 1)
        self.assertEqual(leg["seconds"], [[48, 104]])
        drive = leg["points"]
        self.assertEqual(len(drive), 98)
        self.assertEqual(drive[0], [2750.61, -2419.57, 20.90])
        self.assertEqual(drive[-1], [2306.03, -1918.74, 21.03])
        self.assertEqual(self.door, (2310.35, -1911.83, 22.01))
        self.assertEqual(routes()["medkit_buy.walk"]["points"][-1], [1547.72, 414.56, 1001.04])
        for key in ("drive_shop.walk", "medkit_buy.walk"):
            self.assertEqual(routes()[key]["part"], "PCAPdroid")
        self.assertEqual(ShopVisit("drive_shop", position=drive[-1], goal=(2307.18, -1918.46, 21)).door,
                         self.door)
        marker = (2310.50, -1911.68, 22.01)
        self.assertEqual(ShopVisit("drive_shop", position=drive[-1], goal=marker).door, marker)

    def test_counter_needs_one_live_pickup_and_never_repeats(self):
        position = (1547.72, 414.56, 1001.04)
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.getbotinterior.return_value = 1
        self.api.getbotposition.return_value = position
        row = dict(x=1547.13, y=414.24, z=1001.04, model_id=1314, spawn_type=23)
        actions = StoryActions()
        for options in ({1: dict(row, model_id=19132)}, {1: row, 2: row}, {1: dict(row, z=999)}):
            self.api.getallpickups.return_value = options
            self.assertIsNone(counter_pickup(self.api, position))
        self.api.getallpickups.return_value = {404: row}
        self.assertIsNone(counter_pickup(self.api, self.door))
        for _ in range(2):
            actions.tick_shop(self.api, "medkit_buy", [], position, True)
        self.api.SendPickup.assert_called_once_with(404)
        self.api.session.sync.send_player_sync.assert_called_once_with()
        self.api.sendchat.assert_not_called()

    def test_medkit_row_is_selected_by_name_and_price(self):
        dialog = dict(dialog_id=0, dialog_style=4, dialog_title="{0099FF}Магазин 24/7",
                      dialog_button1="Купить", dialog_button2="")
        for price in ("300 руб", "300 BC", "3000 руб", "0 руб"):
            dialog["dialog_info"] = "1. Аптечка\t{00CC00}" + price + "\n2. Букет цветов\t150 руб"
            expected = {"r": 1, "l": 0} if price == "300 руб" else None
            self.assertEqual(dialog_choice("medkit_buy", dialog), expected)

    def test_packed_inventory_requires_a_unique_live_slot(self):
        medkit = [22, 1, 3, 0, 0]
        self.assertEqual(named_inventory_item([58, 1, 0, 0, 0] + medkit, "аптечка", None), (22, 3))
        for items in ([], medkit[:-1], medkit + [22, 2, 1, 0, 0], medkit + [58, 1, 3, 0, 0],
                      [22, 0, 1, 0, 0], [22, 1, -1, 0, 0], [22, 1, True, 0, 0], [58, 22, 1, 0, 0]):
            self.assertIsNone(named_inventory_item(items, "аптечка", None))

    def test_one_open_one_use_no_retry_even_after_failure(self):
        for result in (True, False, RuntimeError("timeout")):
            actions = StoryActions()
            self.api.reset_mock()
            self.api.inventory_action.side_effect = [result]
            items = [22, 1, 7, 0, 0]
            with patch("time.monotonic", return_value=0) as clock:
                actions.tick_inventory(self.api, "medkit_use", None, False)
                for clock.return_value in (0, 2, 4, 5, 6):
                    actions.tick_inventory(self.api, "medkit_use", items, True)
                clock.return_value = 15
                actions.tick_inventory(self.api, "medkit_use", None, False)
                actions.tick_inventory(self.api, "medkit_use", [22, 1, 8, 0, 0], True)
                self.assertIn("повтор отключён", actions.status)
            self.api.open_inventory.assert_called_once_with()
            self.api.send_json.assert_not_called()
            self.api.inventory_action.assert_called_once_with(22, 19, position=7, old_position=7)
            self.assertEqual(actions.medkit is not None, result is True)

    def test_late_tick_cannot_skip_menu_or_choose_another_action(self):
        actions = StoryActions()
        items = [22, 1, 4, 0, 0]
        def tick():
            return actions.tick_inventory(self.api, "medkit_use", items, True)
        with patch("time.monotonic", return_value=0) as clock:
            self.assertIn("удерживаю", tick())
            clock.return_value = 12
            self.assertIn("Использовать", tick())
            self.api.inventory_action.assert_not_called()
            for mapping in ({18: "delete_item"}, {19: "delete_item", 18: "use_item"}):
                self.api.INVENTORY_ITEM_ACTIONS = mapping
                clock.return_value += 3
                tick()
                self.assertIn("недоступно", actions.status)
            self.api.INVENTORY_ITEM_ACTIONS = {19: "use_item"}
            clock.return_value += 3
            self.assertIn("Использовать", tick())
            self.api.getbothealth.assert_not_called()
            self.api.inventory_action.assert_not_called()
            clock.return_value += 2
            tick()
            self.api.inventory_action.assert_called_once_with(22, 19, position=4, old_position=4)

    def test_changed_inventory_restarts_hold_even_in_the_same_slot(self):
        actions = StoryActions()
        items = [22, 1, 4, 0, 0]
        def tick():
            return actions.tick_inventory(self.api, "medkit_use", items, True)
        with patch("time.monotonic", return_value=0) as clock:
            tick()
            clock.return_value = 2
            self.assertIn("Использовать", tick())
            clock.return_value = 4
            items = list(items)
            self.assertIn("удерживаю", tick())
            clock.return_value = 6
            items[2] = 9
            self.assertIn("удерживаю слот 9", tick())
            clock.return_value = 8
            self.assertIn("Использовать", tick())
            self.api.inventory_action.assert_not_called()
            clock.return_value = 10
            tick()
            self.api.inventory_action.assert_called_once_with(22, 19, position=9, old_position=9)

    def test_interrupted_press_does_not_consume_the_item(self):
        items = [22, 1, 4, 0, 0]
        for interruption in ("close", "partial", "ambiguous", "stale", "stage", "disconnect"):
            with self.subTest(interruption=interruption), patch("time.monotonic", return_value=0) as clock:
                actions = StoryActions()
                tick = actions.tick_inventory
                tick(self.api, "medkit_use", None, False)
                tick(self.api, "medkit_use", items, True)
                clock.return_value = 2
                tick(self.api, "medkit_use", items, True)
                if interruption == "stage":
                    actions.enter("exit_shop")
                elif interruption == "disconnect":
                    actions.disconnect()
                elif interruption == "stale":
                    tick(self.api, "medkit_use", items, True, current=lambda: False)
                elif interruption == "ambiguous":
                    tick(self.api, "medkit_use", items * 2, True)
                else:
                    tick(self.api, "medkit_use", None, interruption != "close")
                self.assertIsNone(actions.medkit_press)
                clock.return_value = 10
                tick(self.api, "medkit_use", items, True)
                self.api.inventory_action.assert_not_called()
                self.assertNotIn("use_medkit", actions.sent)

    def test_displayed_name_and_positive_unambiguous_quantity(self):
        kit = dict(name="Аптечка (1 ед. )", ga=22, s=4, count=1)
        self.assertEqual(named_inventory_item([kit], "аптечка", None), (22, 4))
        for rows in ([dict(kit, count=0)], [dict(kit, quantity=False)], [dict(kit, name="Аптечка (0 ед.)")],
                     [kit, dict(ga=58, s=4)], [kit, 1], [kit, dict(name="Аптечка")]):
            self.assertIsNone(named_inventory_item(rows, "аптечка", None), rows)

    def test_delayed_inventory_and_move_while_reading_health(self):
        actions = StoryActions()
        with patch("time.monotonic", return_value=10) as clock:
            actions.tick_inventory(self.api, "medkit_use", None, False)
            clock.return_value = 22
            actions.tick_inventory(self.api, "medkit_use", None, False)
            self.assertIn("нет свежего списка", actions.status)
            items = [22, 1, 3, 0, 0]
            current = [True]
            def moved():
                current[0] = False
                return 50
            self.api.getbothealth.side_effect = moved
            for clock.return_value in (22, 24, 26):
                actions.tick_inventory(self.api, "medkit_use", items, True, current=lambda: current[0])
            self.api.getbothealth.assert_called_once_with()
            self.api.inventory_action.assert_not_called()
            self.api.getbothealth.side_effect = None
            items = [22, 1, 0, 0, 0]
            for clock.return_value in (27, 29, 31):
                actions.tick_inventory(self.api, "medkit_use", items, True, current=lambda: True)
        self.api.open_inventory.assert_called_once_with()
        self.api.inventory_action.assert_called_once_with(22, 19, position=0, old_position=0)

    def test_health_does_not_change_quest_and_animation_is_scoped_to_first_exit(self):
        actions = StoryActions()
        self.api.getbothealth.return_value = 50
        with patch("time.monotonic", return_value=0) as clock:
            items = [22, 1, 1, 0, 0]
            for clock.return_value in (-4, -2, 0):
                actions.tick_inventory(self.api, "medkit_use", items, True)
            use = actions.medkit
            self.api.getbothealth.return_value = 100
            self.assertIsNone(use.observe(self.api, "medkit_use", False))
            self.assertIn("жду смены задания", use.describe())
            self.assertNotIn("игра подтвердила", use.describe())
            self.assertIsNone(use.observe(self.api, "medkit_use", True))
            clock.return_value = 4
            self.assertIsNone(use.observe(self.api, "exit_second_shop", False))
            self.assertIn("анимации", use.observe(self.api, "exit_shop", False))
            clock.return_value = 6
            self.assertIsNone(use.observe(self.api, "exit_shop", False))
            self.assertIn("HP 50 → 100", use.describe())
            self.api.setbothealth.assert_not_called()

    def test_rejected_command_blocks_driving_without_spam(self):
        self.api.sendchat.return_value = False
        with patch("time.monotonic", return_value=10) as clock:
            self.assertIn("жду", self.transport.first_engine(self.api, "enter_first"))
            self.api.sendchat.assert_not_called()
            clock.return_value = 12
            for stage in ("enter_first", "drive_shop", "drive_shop"):
                self.assertIn("ошибка", self.transport.first_engine(self.api, stage))
        self.api.sendchat.assert_called_once_with("/e")

    def test_engine_wait_restarts_if_driver_confirmation_is_lost(self):
        engine = self.transport.first_engine
        with patch("time.monotonic", return_value=0) as clock:
            self.assertIn("жду", engine(self.api, "enter_first"))
            clock.return_value = 1
            self.api.getbotsyncstate.return_value = "onfoot"
            self.assertIn("посадки", engine(self.api, "enter_first"))
            clock.return_value = 5
            self.api.getbotsyncstate.return_value = "vehicle"
            self.assertIn("жду", engine(self.api, "drive_shop"))
            clock.return_value = 6
            self.api.getbotvehicle.return_value["seat_id"] = 1
            self.assertIn("водителя", engine(self.api, "drive_shop"))
            clock.return_value = 8
            self.api.getbotvehicle.return_value["seat_id"] = 0
            self.assertIn("жду", engine(self.api, "drive_shop"))
            self.api.session.connected = False
            self.assertIn("соединения", engine(self.api, "drive_shop"))
            clock.return_value = 10
            self.api.session.connected = True
            self.assertIn("жду", engine(self.api, "drive_shop"))
            clock.return_value = 11.99
            self.assertIn("жду", engine(self.api, "drive_shop"))
            self.api.sendchat.assert_not_called()
            clock.return_value = 12
            self.assertIn("отправлена", engine(self.api, "drive_shop"))
        self.api.sendchat.assert_called_once_with("/e")

    def test_wait_starts_only_after_stopping_at_marker(self):
        self.api.getbotsyncstate.return_value = "onfoot"
        self.visit.prepare(self.api, "drive_shop", self.door)
        self.api.getbottargetposition.return_value = self.door
        self.assertIn("жду остановки", self.visit.stand(self.api))
        self.api.getbottargetposition.return_value = None
        self.api.getbotposition.return_value = (self.door[0]+1, *self.door[1:])
        self.assertIn("ещё не на точке", self.visit.stand(self.api))
        self.assertIsNone(self.visit.arrived)
        self.api.session.sync.send_player_sync.assert_not_called()

    def test_entry_timeout_and_log(self):
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.getallpickups.return_value = {81: dict(zip("xyz", self.door))}
        self.visit.prepare(self.api, "drive_shop", self.door)
        with patch("time.monotonic") as clock:
            for now in [0, 1, 2, 4, 12, 14]:
                clock.return_value = now
                status = self.visit.stand(self.api)
        self.api.getallpickups.assert_not_called()
        self.api.session.sync.send_player_sync.assert_called_once_with()
        self.api.SendPickup.assert_not_called()
        self.api.pickup_interact.assert_not_called()
        details = {"story_shop": self.visit.snapshot(), "story_progress": {"stage_id": "drive_shop"},
                   "story_action_status": status, "character": {"position": self.door, "interior": 0}}
        log = format_story_log(1, {"online": True}, details, True)
        for word in ("у метки входа", "интерьер 0", "вход не подтверждён", "14 с", "0.00 м", "2310.35"):
            self.assertIn(word, log)
        self.assertNotIn("Поиск у двери", log)
        self.assertNotIn("пикап", log.lower())

    def test_both_shops_wait_for_automatic_transfer_despite_nearby_pickup(self):
        self.api.getbotsyncstate.return_value = "onfoot"
        for entrance, purchase in (("drive_shop", "medkit_buy"), ("enter_shop", "repair_buy")):
            with self.subTest(entrance=entrance):
                self.api.reset_mock()
                self.api.getbotinterior.return_value = 0
                visit = ShopVisit(entrance)
                door = visit.door
                self.api.getbotposition.return_value = door
                self.api.getallpickups.return_value = {81: dict(x=door[0]+1, y=door[1], z=door[2])}
                with patch("time.monotonic", side_effect=[0, 3, 15]):
                    for stage in (entrance, purchase, purchase):
                        visit.prepare(self.api, stage, door)
                        self.assertEqual(visit.snapshot()["target"], door)
                        self.assertIn("жду переноса", visit.stand(self.api))
                self.api.getallpickups.assert_not_called()
                self.api.SendPickup.assert_not_called()
                self.api.pickup_interact.assert_not_called()
                self.assertFalse(visit.inside)
                self.api.session.sync.send_player_sync.assert_called_once_with()
                entry = (1545.65, 416.5, 1001.04)
                self.api.getbotposition.return_value = entry
                self.assertIn("жду смены интерьера", visit.prepare(self.api, purchase, entry))
                self.assertFalse(visit.inside)
                self.api.getbotinterior.return_value = 1
                for _ in range(3):
                    self.assertIsNone(visit.prepare(self.api, purchase, entry))
                self.assertEqual(self.api.session.sync.send_player_sync.call_count, 2)
                self.assertTrue(visit.inside)

    def test_interior_id_before_player_position(self):
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.getbotinterior.return_value = 3
        self.assertIn("жду координаты", self.visit.prepare(self.api, "medkit_buy", self.door))
        self.assertFalse(self.visit.inside)
        self.api.session.sync.send_player_sync.assert_not_called()
        self.api.getbotposition.return_value = (1545.65, 416.5, 1001.04)
        self.assertIsNone(self.visit.prepare(self.api, "medkit_buy", (1545.65, 416.5, 1001.04)))
        self.assertTrue(self.visit.inside)

    def test_live_goal_for_a_different_store(self):
        visit = ShopVisit("drive_shop", position=(10, 4, 1), goal=(20, 4, 1))
        self.assertEqual(visit.door, (20, 4, 1))
        far = ShopVisit("drive_shop", position=(10, 4, 1), goal=(80, 4, 1))
        self.assertEqual(far.door, self.door)

    def test_door_marker_arrives_during_final_step(self):
        path = RecordedRoute()
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.MoveToCoord.return_value = 1
        self.api.getbotposition.return_value = routes()["drive_shop.walk"]["points"][-2]
        path.tick(self.api, "drive_shop", True, None, door_target=self.door)
        self.assertEqual(self.api.MoveToCoord.call_args.args, self.door)
        self.api.getbotposition.return_value = self.door
        shifted = (self.door[0] + 0.7, *self.door[1:])
        self.visit.prepare(self.api, "drive_shop", self.door, goal=shifted)
        path.tick(self.api, "drive_shop", True, None, door_target=self.visit.door)
        self.assertEqual(self.api.MoveToCoord.call_args.args, shifted)
        self.api.getbotposition.return_value = shifted
        path.tick(self.api, "drive_shop", True, None, door_target=shifted)
        self.assertEqual(path.finish, "door")

    def test_late_door_pin_after_standing_retargets_even_within_old_tolerance(self):
        path = RecordedRoute()
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.MoveToCoord.return_value = 42
        marker = (2310.49927, -1911.67737, 22.00875)
        path.tick(self.api, "drive_shop", True, None, door_target=self.visit.door)
        self.assertEqual(path.finish, "door")
        self.visit.stand(self.api)
        self.visit.prepare(self.api, "drive_shop", self.door, goal=marker)
        path.tick(self.api, "drive_shop", True, None, door_target=self.visit.door)
        self.api.MoveToCoord.assert_called_once()
        self.assertEqual(self.api.MoveToCoord.call_args.args, marker)
        self.assertIsNone(self.visit.arrived)
        self.assertIsNone(path.finish)
        self.api.getbotposition.return_value = marker
        self.visit.prepare(self.api, "drive_shop", marker, goal=None)
        path.tick(self.api, "drive_shop", True, None, door_target=self.visit.door)
        self.assertEqual(path.finish, "door")
        self.assertEqual(self.visit.door, marker)
        self.assertFalse(self.visit.inside)
        self.api.SendPickup.assert_not_called()

    def test_curb_before_marker_removal_is_not_skipped(self):
        path = RecordedRoute()
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.MoveToCoord.return_value = 43
        self.api.getbotposition.return_value = (2308.67, -1911.48, 21.85)
        path.tick(self.api, "drive_shop", True, None, door_target=self.visit.door)
        self.assertEqual(self.api.MoveToCoord.call_args.args, (2308.83, -1911.50, 22.01))
        self.api.getbotposition.return_value = self.api.MoveToCoord.call_args.args
        self.visit.prepare(self.api, "drive_shop", self.api.getbotposition(), goal=None)
        path.tick(self.api, "drive_shop", True, None, door_target=self.visit.door)
        self.assertEqual(self.api.MoveToCoord.call_args.args, self.door)

    def test_pin_switch_overrides_old_checkpoint_and_delays_exit(self):
        feed = GPSFeed()
        feed.enter("drive_shop")
        parking = (2307.18, -1918.46, 21.0)
        feed.set_checkpoint(parking)
        feed.set_icon(0, dict(position=parking, type=85, style=0))
        actions = StoryActions()
        actions.enter("drive_shop")
        with patch("time.monotonic", return_value=0) as now:
            self.transport.exit_at_shop(actions, self.api, shop_marker(feed))
            now.return_value = 2
            self.transport.exit_at_shop(actions, self.api, shop_marker(feed))
            self.api.setbotvehicle.assert_not_called()
            feed.set_icon(0, dict(position=self.door, type=85, style=0))
            self.assertEqual(shop_marker(feed), self.door)
            for t in (2, 2.6):
                now.return_value = t
                self.transport.exit_at_shop(actions, self.api, shop_marker(feed))
            self.api.setbotvehicle.assert_not_called()
            for t in (2.64, 4):
                now.return_value = t
                self.transport.exit_at_shop(actions, self.api, shop_marker(feed))
            self.api.setbotvehicle.assert_called_once_with(0)
            feed.set_icon(0, None)
            self.assertIsNone(shop_marker(feed))

    def test_missed_entry_repeats_only_the_local_walk_once(self):
        path = RecordedRoute()
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.MoveToCoord.side_effect = range(1, 10)
        def step(t):
            now.return_value = t
            pos = self.api.getbotposition()
            self.assertIsNone(self.visit.prepare(self.api, "drive_shop", pos, goal=self.door, route=path))
            path.tick(self.api, "drive_shop", True, None, door_target=self.visit.door)
            if path.finish:
                self.visit.stand(self.api)
            else:
                self.api.getbotposition.return_value = self.api.MoveToCoord.call_args.args
        with patch("time.monotonic") as now:
            step(0)
            step(9.99)
            self.api.MoveToCoord.assert_not_called()
            for t in (10, 11, 12, 13, 14, 30, 90):
                step(t)
        self.assertEqual([list(c.args) for c in self.api.MoveToCoord.call_args_list],
                         routes()["drive_shop.walk"]["points"][-4:])
        self.assertEqual(path.finish, "door")
        self.api.SendPickup.assert_not_called()
        self.api.pickup_interact.assert_not_called()
        self.api.sendchat.assert_not_called()

    def test_no_repeat_after_pin_removal_progress_or_buy_task(self):
        self.api.getbotsyncstate.return_value = "onfoot"
        for marker, saved, stage in ((None, False, "drive_shop"), (self.door, True, "drive_shop"),
                                     (self.door, False, "medkit_buy")):
            with self.subTest(marker=marker, saved=saved, stage=stage):
                path = Mock()
                visit = ShopVisit("drive_shop", goal=self.door)
                with patch("time.monotonic", return_value=0) as now:
                    visit.stand(self.api)
                    visit.progress_saved = saved
                    now.return_value = 30
                    visit.prepare(self.api, stage, self.door, goal=marker, route=path)
                    path.repeat_door_approach.assert_not_called()
                    self.assertFalse(visit.inside)

    def test_transfer_while_walking_back_cancels_only_route_movement(self):
        path = RecordedRoute()
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.MoveToCoord.return_value = 74
        self.visit.prepare(self.api, "drive_shop", self.door, goal=self.door, route=path)
        path.tick(self.api, "drive_shop", True, None, door_target=self.door)
        with patch("time.monotonic", return_value=0) as now:
            self.visit.stand(self.api)
            now.return_value = 11
            self.visit.prepare(self.api, "drive_shop", self.door, goal=self.door, route=path)
            path.tick(self.api, "drive_shop", True, None, door_target=self.door)
        self.api.getbottargetposition.return_value = self.api.MoveToCoord.call_args.args
        hold = self.visit.prepare(self.api, "drive_shop", self.door, goal=None, route=path)
        self.assertIn("жду переноса", hold)
        path.tick(self.api, "drive_shop", not hold, None, door_target=self.door)
        self.api.StopMoveToCoord.assert_called_once_with(movement_id=74)
        self.api.getbottargetposition.return_value = None
        self.api.getbotposition.return_value = (1545.65, 416.499, 1001.039)
        self.api.getbotinterior.return_value = 1
        self.assertIsNone(self.visit.prepare(self.api, "medkit_buy", (1545.65, 416.499, 1001.039), route=path))
        self.assertTrue(self.visit.inside)

    def test_door_does_not_report_when_not_ready(self):
        send = self.api.session.sync.send_player_sync
        self.visit.stand(self.api)  # In a car.
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.session.connected = False
        self.visit.stand(self.api)
        self.api.session.connected = True
        self.api.session.sync.enabled = False
        self.visit.stand(self.api)
        self.api.session.sync.enabled = True
        self.api.session.players.bot.frozen = True
        self.visit.stand(self.api)
        self.api.session.players.bot.frozen = False
        self.api.getbotinterior.return_value = 1
        self.visit.stand(self.api)
        send.assert_not_called()
        self.assertIsNone(self.visit.arrived)
        self.api.getbotinterior.return_value = 0
        send.side_effect = [OSError(), False, None]
        self.visit.stand(self.api)
        self.assertIsNone(self.visit.arrived)
        self.visit.stand(self.api)
        self.assertIsNone(self.visit.arrived)
        self.visit.stand(self.api)
        self.visit.stand(self.api)
        self.assertEqual(send.call_count, 3)
        self.assertIsNotNone(self.visit.arrived)
        self.api.setbotposition.assert_not_called()

    def test_counter_and_exit_report_position_before_the_live_pickup(self):
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.getbotinterior.return_value = 1
        counter = (1547.13, 414.24, 1001.04)
        inside_exit = (1544.05, 416.30, 1001.04)
        actions = StoryActions()
        order = []
        self.api.session.sync.send_player_sync.side_effect = lambda: order.append(self.api.getbotposition())
        self.api.SendPickup.side_effect = lambda key: order.append(key)
        for buy, leave, key in (("medkit_buy", "exit_shop", 615), ("repair_buy", "exit_second_shop", 287)):
            self.api.getallpickups.return_value = {
                key: dict(model_id=1314, spawn_type=23, x=counter[0], y=counter[1], z=counter[2]),
                key+1: dict(model_id=19132, spawn_type=23, x=inside_exit[0], y=inside_exit[1], z=inside_exit[2])}
            self.api.getbotposition.return_value = counter
            for _ in range(3):
                actions.tick_shop(self.api, buy, [], counter, True)
            self.api.getbotposition.return_value = inside_exit
            for _ in range(3):
                actions.tick_shop_exit(self.api, leave)
            self.assertEqual(order, [counter, key, inside_exit, key + 1])
            order.clear()
        self.api.pickup_interact.assert_not_called()
        self.api.sendchat.assert_not_called()

    def test_pickup_disappears_during_sync_or_player_leaves(self):
        pos = (1547.13, 414.24, 1001.04)
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.getbotinterior.return_value = 1
        self.api.getbotposition.return_value = pos
        row = dict(model_id=1314, spawn_type=23, x=pos[0], y=pos[1], z=pos[2])
        self.api.getallpickups.return_value = {5: row}
        self.api.session.sync.send_player_sync.side_effect = self.api.getallpickups.return_value.clear
        actions = StoryActions()
        actions.tick_shop(self.api, "medkit_buy", [], pos, True)
        self.api.SendPickup.assert_not_called()
        self.api.getallpickups.return_value = {87: row}
        self.api.getbotposition.return_value = self.door
        actions.tick_shop(self.api, "medkit_buy", [], pos, True)
        self.api.SendPickup.assert_not_called()
        self.api.getbotposition.return_value = pos
        actions.tick_shop(self.api, "medkit_buy", [], pos, True)
        self.api.SendPickup.assert_called_once_with(87)

    def test_exiting_on_marker_without_pickup_never_sends_an_arbitrary_id(self):
        actions = StoryActions()
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.getbotinterior.return_value = 1
        self.api.getbotposition.return_value = (1544.19, 416.25, 1001.04)
        wrong = dict(x=1544.05, y=416.30, z=1001.04, model_id=1314, spawn_type=23)
        right = dict(wrong, model_id=19132)
        for rows in ({}, {75: wrong}, {4: right, 5: right}, {4: dict(right, pickup_id=99)}):
            self.api.getallpickups.return_value = rows
            actions.tick_shop_exit(self.api, "exit_shop")
        self.api.session.sync.send_player_sync.assert_called_once_with()
        self.api.SendPickup.assert_not_called()
        self.api.pickup_interact.assert_not_called()

    def test_retry_finishes_inward_step_after_marker_disappears(self):
        self.api.getbotsyncstate.return_value = "onfoot"
        path = RecordedRoute()
        self.api.MoveToCoord.return_value = 32
        self.visit.retried = self.visit.stepping_back = True
        for pos, goal in [((2306.45, -1912.08, 21.85), self.door), ((2308.83, -1911.50, 22.01), None)]:
            self.api.getbotposition.return_value = pos
            self.assertIsNone(self.visit.prepare(self.api, "drive_shop", pos, goal=goal, route=path))
        path.tick(self.api, "drive_shop", True, None, door_target=self.door)
        self.assertEqual(self.api.MoveToCoord.call_args.args, self.door)
