"""Offline events around the first 24/7. Vehicle numbers are synthetic."""
import unittest
from unittest.mock import Mock, patch

from story_actions import StoryActions
from story_transport import StoryTransport


class ReturnTests(unittest.TestCase):
    def setUp(self):
        self.api = api = Mock()
        self.car = dict(vehicle_id=81, model_id=10, x=12, y=11, z=20)
        api.getvehicle.side_effect = lambda key: api.getallvehicles.return_value.get(key)
        api.getallvehicles.return_value = {81: self.car}
        api.getbotvehicle.return_value = {"vehicle_id": 81, "seat_id": 0}
        api.getbotposition.return_value = (11, 11, 20)
        api.getbottargetposition.return_value = None
        api.getbotinterior.return_value = 0
        api.getbotsyncstate.return_value = "vehicle"
        api.MoveToCoord.return_value = 7
        self.trip = StoryTransport()
        self.trip.car = (81, 10)
        self.actions = StoryActions()
        self.actions.enter("drive_shop")

        def leave(key):
            api.getbotvehicle.return_value.clear()
            api.getbotsyncstate.return_value = "onfoot"
            return True

        api.setbotvehicle.side_effect = leave
        self.trip.exit(self.actions, api)
        api.setbotvehicle.assert_called_once_with(0)
        api.setbotvehicle.reset_mock(side_effect=True)
        api.setbotvehicle.return_value = True
        self.actions.enter("enter_style_car")

    def tick(self, now, pin=None):
        with patch("time.monotonic", return_value=now):
            self.trip.enter(self.actions, self.api, "enter_style_car", pin, {})
        return self.actions.status

    def test_interior_then_late_stream_without_pin(self):
        self.api.getbotinterior.return_value = 1
        self.tick(0)
        self.api.getbotinterior.return_value = 0
        self.api.getallvehicles.return_value = {}
        self.tick(1)
        self.api.setbotvehicle.assert_not_called()
        self.assertEqual(self.trip.car, (81, 10))
        self.api.getallvehicles.return_value = {81: self.car}
        self.tick(3)
        self.api.setbotvehicle.assert_called_once_with(81, seat_id=0)

    def test_marker_cannot_replace_assigned_vehicle(self):
        self.api.getallvehicles.return_value = {18: dict(self.car, vehicle_id=18)}
        self.tick(1, (12, 11, 20))
        self.api.setbotvehicle.assert_not_called()
        self.assertEqual(self.trip.car, (81, 10))

    def test_moving_car_and_two_bounded_requests(self):
        self.car["x"] = 21
        self.tick(0)
        self.api.MoveToCoord.assert_called_once()
        self.car["x"] = 26
        self.api.getbotposition.return_value = (21, 11, 20)
        self.tick(3)
        self.assertEqual(self.api.MoveToCoord.call_args.args, (26, 11, 20))
        self.api.getbotposition.return_value = (25, 11, 20)
        for now in (5, 6, 9, 11, 16, 17, 40):
            state = self.tick(now)
        self.assertEqual(self.api.setbotvehicle.call_count, 2)
        self.assertIn("не подтверждена", state)

    def test_timeout_stops_owned_walk_and_late_car_is_ignored(self):
        self.car["x"] = 22
        self.tick(1)
        self.api.getbottargetposition.return_value = (22, 11, 20)
        self.tick(5)
        self.assertIn("таймаут", self.tick(31))
        self.api.StopMoveToCoord.assert_called_once_with(movement_id=7)
        self.api.getbottargetposition.return_value = None
        self.car["x"] = 12
        self.tick(34)
        self.api.setbotvehicle.assert_not_called()

    def test_invisible_vehicle_has_deadline(self):
        self.api.getallvehicles.return_value = {}
        self.tick(10)
        self.assertIn("таймаут", self.tick(40))
        self.api.getallvehicles.return_value = {81: self.car}
        self.tick(41)
        self.api.setbotvehicle.assert_not_called()

    def test_stale_quest_or_other_model_does_not_authorize_entry(self):
        self.car["model_id"] = 11
        self.tick(0)
        self.car["model_id"] = 10
        self.trip.enter(self.actions, self.api, "enter_style_car", None, {}, current=lambda: False)
        self.actions.enter("drive_style")
        self.tick(1)
        self.api.setbotvehicle.assert_not_called()

    def test_seat_alone_is_not_driver_sync(self):
        self.tick(0)
        seat = self.api.getbotvehicle.return_value
        seat.update(vehicle_id=81, seat_id=0)
        self.assertFalse(self.trip.driving_assigned(self.api))
        self.assertIn("синхронизации", self.tick(6))
        self.api.getbotsyncstate.return_value = "vehicle"
        for vehicle_id, seat_id in ((3, 0), (81, 1)):
            seat.update(vehicle_id=vehicle_id, seat_id=seat_id)
            self.assertFalse(self.trip.driving_assigned(self.api))
            self.tick(7)
        seat.update(seat_id=0)
        self.assertTrue(self.trip.driving_assigned(self.api))
        self.assertIn("жду задания", self.tick(8))
        self.api.setbotvehicle.assert_called_once_with(81, seat_id=0)
        self.api.MoveToCoord.assert_not_called()
