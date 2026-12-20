import math
import unittest

from story_paths import GAPS, INDOORS, POINTS, TASKS, TRACKS, PathFollower
from story_route import FIRST_SHOP_ROUTE, FIRST_SHOP_FOOT_ROUTE, CALL_GATE_INDEX
from story_styling import ROUTE


class Sim:
    def __init__(self, path):
        self.pos = POINTS[path][0]
        self.interior = int(path in INDOORS)
        self.sync = "vehicle" if TRACKS[path]["mode"] == "vehicle" else "onfoot"
        self.target = None
        self.moves = []
        self.exits = []

    def getbotsyncstate(self):
        return self.sync

    def getbotposition(self):
        return self.pos

    def getbotinterior(self):
        return self.interior

    def getbottargetposition(self):
        return self.target

    def MoveToCoord(self, *point, mode, completion_distance, stop_on_dialog):
        if self.target or not stop_on_dialog or (mode == "vehicle") != (self.sync == "vehicle"):
            raise AssertionError("incorrect or overlapping move")
        self.target = point
        self.moves.append(point)

    def setbotvehicle(self, vehicle):
        self.exits.append(vehicle)
        return True


def activate(key):
    follower = PathFollower()
    if key == "ore":
        follower.quest("Переодеться в рабочую форму")
        follower.job_requested = True
        follower.hide()
    elif key == "first_car":
        follower.quest("Сесть в “ласточку” дяди Славы")
    elif key.endswith("_return"):
        follower.quest("Сесть в автомобиль")
    else:
        follower.quest(next(task for task, paths in TASKS.items() if key in paths))
    return follower


class RecordedPaths(unittest.TestCase):
    def test_geometry_and_sources(self):
        self.assertEqual(len(TRACKS), 30)
        self.assertNotIn("food", TRACKS)
        self.assertNotIn("перекусить в уличном киоске", TASKS)
        self.assertEqual(FIRST_SHOP_FOOT_ROUTE, POINTS["first_door"])
        self.assertEqual(FIRST_SHOP_ROUTE, POINTS["first_shop"])
        self.assertEqual(ROUTE, POINTS["styling"])
        self.assertLess(math.dist(FIRST_SHOP_ROUTE[CALL_GATE_INDEX], (2237,-2096,21)), 14)
        end = 0
        for key, path in POINTS.items():
            track = TRACKS[key]
            start, stop = track["seconds"]
            self.assertTrue(end <= start < stop, key)
            end = stop
            self.assertGreaterEqual(track["samples"], len(path))
            self.assertGreater(len(path), 1)
            for a, b in zip(path, path[1:]):
                self.assertEqual(len(a), 3)
                self.assertTrue(0 < math.dist(a,b) <= (27.02 if track["mode"] == "vehicle" else 5.02), key)
                self.assertLess(abs(a[2]-b[2]), 4)

    def test_each_recorded_leg_in_order_with_motion_confirmation(self):
        dedicated = {"first_shop", "first_door", "styling", "medkit", "first_exit"}
        for key, path in POINTS.items():
            if key in dedicated:
                continue
            with self.subTest(path=key):
                follower, api = activate(key), Sim(key)
                for i in range(len(path)+1):
                    result = follower.tick(api, False, False, i)
                    if result != "route_dispatched":
                        break
                    self.assertEqual(follower.key, key)
                    self.assertEqual(follower.tick(api, False, False, i), "route_moving")
                    api.pos, api.target = api.target, None
                expected = "route_wait_transfer" if key in GAPS else "route_wait_park" if key == "home_park" else None
                self.assertEqual(result, expected)
                self.assertTrue(api.moves)
                self.assertLessEqual(math.dist(api.pos,path[-1]), 4 if key == "home_park" else 0.65)
                indices = [path.index(p) for p in api.moves]
                self.assertEqual(indices, sorted(set(indices)))

    def test_no_interpolation_through_unobserved_world_changes(self):
        for key, after in GAPS.items():
            follower, api = activate(key), Sim(key)
            api.pos = POINTS[key][-1]
            self.assertEqual(follower.tick(api, False, False, 0), "route_wait_transfer")
            api.pos = (0, 0, 0)
            self.assertEqual(follower.tick(api, False, False, 1), "route_wait_transfer")
            api.pos, api.sync = POINTS[after][0], "onfoot"
            self.assertEqual(follower.tick(api, False, False, 2), "route_wait_transfer")
            self.assertFalse(api.moves)
            api.sync = "vehicle"
            self.assertEqual(follower.tick(api, False, False, 3), "route_dispatched")
            self.assertEqual(api.target, POINTS[after][1])

    def test_stop_then_exit_then_walk_without_repeated_exit(self):
        for key, parked, foot in (("canister","pull_out","canister"),
                                   ("mine_door","mine_park","mine_door"),
                                   ("home_park","home_park","farewell")):
            follower, api = activate(key), Sim(parked)
            api.pos = POINTS[parked][-1]
            self.assertEqual(follower.tick(api, False, False, 0), "route_wait_park")
            self.assertEqual(follower.tick(api, False, False, 1), "route_wait_exit")
            self.assertEqual(follower.tick(api, False, False, 2), "route_wait_exit")
            self.assertEqual(api.exits, [0])
            api.sync, api.pos = "onfoot", POINTS[foot][0]
            self.assertEqual(follower.tick(api, False, False, 3), "route_dispatched")
            self.assertEqual(follower.key, foot)

    def test_stale_unknown_or_incompatible_state(self):
        follower, api = activate("belt"), Sim("belt")
        for frozen, busy in ((None,False),(True,False),(False,True)):
            self.assertIsNone(follower.tick(api, frozen, busy, 0))
        api.interior = 0
        self.assertIsNone(follower.tick(api, False, False, 0))
        api.interior, api.pos = 1, (math.nan,0,0)
        self.assertIsNone(follower.tick(api, False, False, 0))
        api.pos = POINTS["belt"][0]
        follower.quest("Задание изменилось")
        self.assertIsNone(follower.tick(api, False, False, 0))
        self.assertFalse(api.moves)

    def test_duplicate_task_and_interrupted_move(self):
        follower, api = activate("fuel"), Sim("fuel")
        self.assertEqual(follower.tick(api, False, False, 0), "route_dispatched")
        follower.quest("Ехать на заправку")
        self.assertEqual(follower.tick(api, False, False, 1), "route_moving")
        api.target = None
        self.assertEqual(follower.tick(api, False, False, 2), "route_failed")
        self.assertEqual(follower.tick(api, False, False, 3), "route_failed")
        self.assertEqual(len(api.moves), 1)

    def test_resume_in_middle_of_drive(self):
        follower, api = activate("fuel"), Sim("fuel")
        path = POINTS["fuel"]
        api.pos = tuple((x+y)/2 for x,y in zip(path[12],path[13]))
        self.assertEqual(follower.tick(api, False, False, 0), "route_dispatched")
        self.assertEqual(api.target, path[13])

    def test_no_mining_approach_without_job_request(self):
        follower, api = activate("locker"), Sim("ore")
        follower.hide()
        self.assertIsNone(follower.tick(api, False, False, 1))
        self.assertFalse(api.moves)


class RideSkip(unittest.TestCase):
    OFFER = dict(o=1, t=7, s=12, b=0, d=10, i="Хочешь пропустить поездку?", k="Да")

    def setup_ride(self, key):
        from unittest.mock import Mock
        follower, api = activate(key), Sim(key)
        api.pos = POINTS[key][-3]
        api.is_connected = lambda: True
        api.send_notification_response = Mock()
        api.StopMoveToCoord = Mock(side_effect=lambda **kw: setattr(api, "target", None))
        self.assertEqual(follower.tick(api, False, False, 0), "route_dispatched")
        return follower, api

    def test_skip_once_and_wait_for_driver_at_new_position(self):
        for key, after in GAPS.items():
            f, api = self.setup_ride(key)
            f.notification(self.OFFER, 1)
            self.assertEqual(f.tick(api, False, False, 1.2), "route_skip_requested")
            api.StopMoveToCoord.assert_called_once()
            self.assertIsNone(api.target)
            f.notification(self.OFFER, 2)
            f.hide()
            self.assertEqual(f.tick(api, False, False, 3), "route_wait_transfer")
            api.pos = POINTS[after][0]
            api.sync = "onfoot"
            self.assertEqual(f.tick(api, False, False, 4), "route_wait_transfer")
            api.sync = "vehicle"
            self.assertEqual(f.tick(api, True, False, 5), "route_wait_transfer")
            self.assertEqual(len(api.moves), 1)
            self.assertEqual(f.tick(api, False, False, 6), "route_dispatched")
            self.assertEqual(api.target, POINTS[after][1])
            api.send_notification_response.assert_called_once_with(notification_type=7, notification_s=12, button=0)

    def test_notification_close_expiry_unexpected_button_or_price(self):
        for change in ({"k":"Нет"}, {"o":0}, {"s":False}, {"price":1},
                       {"b":-1}, {"i":"Другой вопрос?"}, {"d":0}):
            f, api = self.setup_ride("mine_road")
            f.notification(dict(self.OFFER, **change), 1)
            f.tick(api,False,False,2)
            api.send_notification_response.assert_not_called()
        for close in (True, False):
            f, api = self.setup_ride("home_road")
            f.notification(self.OFFER, 1)
            if close:
                f.notification({"c": 1}, 2)
            f.tick(api, False, False, 3 if close else 11)
            api.send_notification_response.assert_not_called()

    def test_missing_transfer_and_new_task(self):
        f, api = self.setup_ride("mine_road")
        f.notification(self.OFFER, 0)
        self.assertEqual(f.tick(api, False, False, 1), "route_skip_requested")
        self.assertEqual(f.tick(api, True, False, 16), "route_transfer_timeout")
        self.assertEqual(len(api.moves), 1)
        f.quest("Войти в шахту")
        self.assertIsNone(f.tick(api,False,False,17))
        api.send_notification_response.assert_called_once()

    def test_do_not_skip_away_from_segment_or_on_other_quest(self):
        for key in ("fuel", "mine_road"):
            f, api = self.setup_ride(key)
            if key == "mine_road":
                api.pos = POINTS[key][0]
            f.notification(self.OFFER, 0)
            f.tick(api,False,False,1)
            api.send_notification_response.assert_not_called()
            api.StopMoveToCoord.assert_not_called()
