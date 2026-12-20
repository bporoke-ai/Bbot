import unittest
from unittest.mock import Mock

from story_live import rental_at_marker
from story_medkit import FirstShop, BUY, USE, EXIT
from story_route import LaterWalk, QuestDrive
from story_styling import StylingDrive, ROUTE


class BoardingTests(unittest.TestCase):
    def setUp(self):
        self.shop = FirstShop()
        self.shop.quest(BUY)
        self.shop.quest(USE)
        self.shop.use_sent = True
        self.shop.quest(EXIT)
        self.shop.inv_closed = True
        self.drive = StylingDrive()
        self.destination = "Отправиться в Стайлинг-центр"

    def test_destination_arrives_before_driver_sync(self):
        self.shop.quest(self.destination)
        self.drive.quest(self.destination)
        self.assertFalse(self.shop.active)
        self.assertTrue(self.drive.needs_boarding(self.shop, "onfoot", 0))
        cars = {7: dict(x=103, y=100, z=20), 8: dict(x=102, y=100, z=20)}
        gps = {1: dict(type=85, style=0, position=(102, 100, 20))}
        self.assertEqual(rental_at_marker(cars, (100, 100, 20), gps, 7)[0], 7)
        self.assertIsNone(rental_at_marker(cars, (100, 100, 20), gps, 9))
        self.assertIsNone(rental_at_marker(cars, (100, 100, 20), {}, 7))
        self.assertFalse(self.drive.needs_boarding(self.shop, "vehicle", 0))
        self.assertIsNotNone(self.drive.next_point(ROUTE[0], False))
        self.assertFalse(self.drive.needs_boarding(self.shop, "onfoot", 0))

    def test_boarding_requires_exit_but_not_saved_rental(self):
        self.drive.quest(self.destination)
        self.assertTrue(self.drive.needs_boarding(self.shop, "onfoot", 0))
        self.assertFalse(self.drive.needs_boarding(self.shop, "onfoot", 1))
        self.shop.inv_closed = False
        self.assertFalse(self.drive.needs_boarding(self.shop, "onfoot", 0))


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.getbotposition.return_value = (0, 0, 10)
        self.api.getbotinterior.return_value = 0
        self.api.getbotsyncstate.return_value = "vehicle"
        self.api.getbottargetposition.return_value = None
        self.route = QuestDrive()
        self.route.quest("Ехать на заправку")

    def test_one_move_per_fresh_point(self):
        self.route.observe("checkpoint", (15, 5, 10))
        self.assertEqual(self.route.tick(self.api, False, False), "route_dispatched")
        self.api.MoveToCoord.assert_called_once_with(15, 5, 10, mode="vehicle",
                                                     completion_distance=1.5, stop_on_dialog=True)
        self.route.observe("checkpoint", (15, 5, 10))
        self.assertEqual(self.route.tick(self.api, False, False), "route_wait_next")
        self.route.quest("Отправиться к шахте")
        self.assertEqual(self.route.tick(self.api, False, False), "route_wait_checkpoint")
        self.route.observe("race", (22, 3, 10))
        self.assertEqual(self.route.tick(self.api, False, False), "route_dispatched")
        self.assertEqual(self.api.MoveToCoord.call_count, 2)

    def test_leaving_fuel_station_uses_only_new_target(self):
        self.route.observe("checkpoint", (15, 5, 10))
        self.route.quest("Отъехать от заправки")
        self.assertEqual(self.route.tick(self.api, False, False), "route_wait_checkpoint")
        self.route.observe("checkpoint", (19, 5, 10))
        self.assertEqual(self.route.tick(self.api, False, False), "route_dispatched")

    def test_unknown_distant_and_conflicting_targets(self):
        for point in [(0, 90, 10), (15, 2, 20), (1, float("nan"), 10), None]:
            self.route.observe("checkpoint", point)
            self.route.tick(self.api, False, False)
        self.route.observe("checkpoint", (20, 2, 10))
        self.route.observe("race", (30, 2, 10))
        self.assertEqual(self.route.tick(self.api, False, False), "route_wait_checkpoint")
        self.route.quest("Купить аптечку")
        self.route.observe("race", (3, 2, 10))
        self.route.tick(self.api, False, False)
        self.api.MoveToCoord.assert_not_called()

    def test_no_motion_while_busy_frozen_or_on_foot(self):
        self.route.observe("race", (11, 0, 10))
        self.route.tick(self.api, True, False)
        self.route.tick(self.api, False, True)
        self.api.getbotsyncstate.return_value = "onfoot"
        self.route.tick(self.api, False, False)
        self.api.MoveToCoord.assert_not_called()


class LaterWalkTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.getbotsyncstate.return_value = "vehicle"
        self.api.getbottargetposition.return_value = None
        self.api.getbotposition.return_value = (1, 0, 5)
        self.api.getbotinterior.return_value = 0
        self.api.setbotvehicle.return_value = True
        self.walk = LaterWalk()
        self.walk.quest("Войти в магазин «24/7»")
        self.walk.observe((18, 0, 5))

    def test_wait_for_stop_exit_once_then_walk(self):
        self.assertEqual(self.walk.tick(self.api, False, 0), "foot_wait_park")
        self.api.getbotposition.return_value = (7, 0, 5)
        self.assertEqual(self.walk.tick(self.api, False, 2), "foot_wait_park")
        self.api.setbotvehicle.assert_not_called()
        for now in (3, 5):
            self.assertEqual(self.walk.tick(self.api, False, now), "foot_wait_exit")
        self.api.setbotvehicle.assert_called_once_with(0)
        self.api.MoveToCoord.assert_not_called()
        self.api.getbotsyncstate.return_value = "onfoot"
        self.assertEqual(self.walk.tick(self.api, False, 6), "foot_dispatched")
        self.assertEqual(self.walk.tick(self.api, False, 7), "foot_wait_next")
        self.api.MoveToCoord.assert_called_once_with(18, 0, 5, mode="walk", completion_distance=0.5,
                                                     stop_on_dialog=True)

    def test_canister_and_conveyor_require_fresh_points(self):
        self.api.getbotsyncstate.return_value = "onfoot"
        for task in ("Купить канистру с бензином", "Сдайте руду на ленту"):
            self.walk.quest(task)
            self.assertEqual(self.walk.tick(self.api, False, 0), "foot_wait_checkpoint")
            self.walk.observe((10, 0, 5))
            self.assertEqual(self.walk.tick(self.api, False, 1), "foot_dispatched")
        self.assertEqual(self.api.MoveToCoord.call_count, 2)

    def test_mine_checkpoint_must_belong_to_current_task(self):
        self.api.getbotsyncstate.return_value = "onfoot"
        for task in ("Войти в шахту", "Переодеться в рабочую форму", "Сдать руду на пункт",
                     "Уволиться с работы и сдать форму", "Выйти из шахты"):
            with self.subTest(task=task):
                self.walk.quest(task)
                self.assertEqual(self.walk.tick(self.api, False, 0), "foot_wait_checkpoint")
                self.walk.observe((10, 0, 5))
                self.assertEqual(self.walk.tick(self.api, False, 1), "foot_dispatched")
                self.walk.observe((10, 0, 5))
                self.assertEqual(self.walk.tick(self.api, False, 2), "foot_wait_next")
        self.assertEqual(self.api.MoveToCoord.call_count, 5)

    def test_invalid_frozen_or_cleared_point(self):
        for point in (None, (55, 0, 5), (10, 0, 11), (float("nan"), 0, 5)):
            self.walk.observe(point)
            self.walk.tick(self.api, False, 0)
            self.walk.tick(self.api, False, 2)
        self.walk.observe((8, 0, 5))
        self.walk.tick(self.api, True, 3)
        self.api.getbottargetposition.return_value = (7, 0, 5)
        self.walk.tick(self.api, False, 4)
        self.walk.quest(None)
        self.api.getbottargetposition.return_value = None
        self.walk.observe((8, 0, 5))
        self.walk.tick(self.api, False, 6)
        self.api.setbotvehicle.assert_not_called()
        self.api.MoveToCoord.assert_not_called()

    def test_refused_exit_is_terminal(self):
        self.api.setbotvehicle.return_value = False
        self.walk.tick(self.api, False, 0)
        for now in (1, 2):
            self.assertEqual(self.walk.tick(self.api, False, now), "foot_failed")
        self.api.setbotvehicle.assert_called_once()
