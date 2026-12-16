import unittest
from unittest.mock import Mock, patch

from story_log import format_story_log
from story_shop import ShopVisit
from story_transport import StoryTransport


class ShopTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.session.connected = True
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
        self.send = Mock()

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

    def test_no_pickup_while_moving_or_off_marker(self):
        row = dict(zip("xyz", self.door))
        self.api.getallpickups.return_value = {81: row, 80: dict(row, x=50)}
        self.visit.prepare(self.api, "drive_shop", self.door)
        self.api.getbottargetposition.return_value = self.door
        self.visit.stand(self.api, self.send)
        self.api.getbottargetposition.return_value = None
        self.api.getbotposition.return_value = (self.door[0]+1, *self.door[1:])
        self.visit.stand(self.api, self.send)
        self.send.assert_not_called()

    def test_entry_timeout_and_log(self):
        self.api.getallpickups.return_value = {81: dict(zip("xyz", self.door))}
        self.visit.prepare(self.api, "drive_shop", self.door)
        with patch("time.monotonic") as clock:
            for now in [0, 1, 2, 4, 12, 14]:
                clock.return_value = now
                status = self.visit.stand(self.api, self.send)
        self.assertEqual([c.args[3] for c in self.send.call_args_list], ["pickup", "interact"])
        details = {"story_shop": self.visit.snapshot(), "story_progress": {"stage_id": "drive_shop"},
                   "story_action_status": status, "character": {"position": self.door, "interior": 0}}
        log = format_story_log(1, {"online": True}, details, True)
        for word in ("ID 81", "интерьер 0", "вход не подтверждён", "14 с", "0.00 м", "2310.62"):
            self.assertIn(word, log)

    def test_no_arbitrary_pickup_or_repeat_if_ambiguous(self):
        for count in (0, 2):
            visit = ShopVisit("enter_shop")
            self.api.getbotposition.return_value = visit.door
            self.api.getallpickups.return_value = {i: dict(zip("xyz", visit.door)) for i in range(count)}
            visit.prepare(self.api, "repair_buy", visit.door)
            self.assertIsNone(visit.pickup)
            self.send.reset_mock()
            with patch("time.monotonic", side_effect=[10, 13, 16]):
                for _ in range(3):
                    visit.stand(self.api, self.send)
            self.assertEqual(self.send.call_count, 1)
            self.assertEqual(self.send.call_args.args[-1], "interact")

    def test_interior_id_before_player_position(self):
        self.api.getbotinterior.return_value = 3
        self.assertIn("жду координаты", self.visit.prepare(self.api, "medkit_buy", self.door))
        self.assertFalse(self.visit.inside)
        self.assertIsNone(self.visit.prepare(self.api, "medkit_buy", (1545.65, 416.5, 1001.04)))
        self.assertTrue(self.visit.inside)

    def test_live_goal_for_a_different_store(self):
        visit = ShopVisit("drive_shop", position=(10, 4, 1), goal=(20, 4, 1))
        self.assertEqual(visit.door, (20, 4, 1))
        far = ShopVisit("drive_shop", position=(10, 4, 1), goal=(80, 4, 1))
        self.assertEqual(far.door, self.door)

    def test_pickup_streamed_during_final_step(self):
        from story_routes import RecordedRoute, routes
        path = RecordedRoute()
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.MoveToCoord.return_value = 1
        self.api.getbotposition.return_value = routes()["drive_shop.walk"]["points"][-2]
        path.tick(self.api, "drive_shop", True, None, door_target=self.door)
        self.assertEqual(self.api.MoveToCoord.call_args.args, self.door)
        self.api.getbotposition.return_value = self.door
        shifted = (self.door[0] + 1, *self.door[1:])
        path.tick(self.api, "drive_shop", True, None, door_target=shifted)
        self.assertEqual(self.api.MoveToCoord.call_args.args, shifted)
        self.api.getbotposition.return_value = shifted
        path.tick(self.api, "drive_shop", True, None, door_target=shifted)
        self.assertEqual(path.finish, "door")
