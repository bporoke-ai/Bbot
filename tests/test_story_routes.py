"""Recorded paths must stay local and must not advance the quest by themselves."""
import csv
import gzip
import math
from pathlib import Path
import unittest
from unittest.mock import Mock

from story_gps import DRIVE_TASKS
from story_guard import MILESTONES
from story_routes import RecordedRoute, routes

CAR = (17, 1)


class Client:
    def __init__(self, key):
        self.pos = routes()[key]["points"][0]
        self.sync = "vehicle" if key.endswith(".vehicle") else "onfoot"
        self.target = None
        self.moves = []
        self.stops = []

    def getbotsyncstate(self):
        return self.sync

    def getbotposition(self):
        return self.pos

    def getbotvehicle(self):
        return {"seat_id": 0, "vehicle_id": CAR[0]}

    def getbottargetposition(self):
        return self.target

    def MoveToCoord(self, *xyz, mode, stop_on_dialog, randomization, **kwargs):
        assert self.target is None and stop_on_dialog and randomization == 0
        self.moves.append((mode, xyz))
        self.target = xyz
        return len(self.moves)

    def StopMoveToCoord(self, movement_id):
        self.stops.append(movement_id)
        if movement_id == len(self.moves):
            self.target = None

    def arrive(self):
        self.pos, self.target = self.target, None


class TestRecordedRoute(unittest.TestCase):
    def test_points_are_samples_from_the_declared_video_windows(self):
        root = Path(__file__).resolve().parents[1] / "story_evidence"
        for part, count in enumerate([10097, 9950, 7598], 1):
            with gzip.open(root / f"10001636{part + 16}.csv.gz", "rt") as f:
                frames = {int(r["frame"]): tuple(float(r[k]) for k in ("x", "y", "z"))
                          for r in csv.DictReader(f)}
            self.assertEqual(len(frames), count)
            for key, leg in routes().items():
                if leg["part"] != part:
                    continue
                samples = iter(frames[i] for start, end in leg["seconds"]
                               for i in range(round(start * 30), round(end * 30) + 1) if i in frames)
                for xyz in leg["points"]:
                    self.assertIn(tuple(xyz), samples, key)
                    self.assertGreater(xyz[2], 0, key)

    def test_all_legs_in_order(self):
        self.assertEqual({key.split(".")[0] for key in routes() if key.endswith(".vehicle")}, DRIVE_TASKS)
        runner = RecordedRoute()
        for key, leg in routes().items():
            with self.subTest(key=key):
                api = Client(key)
                name, mode = key.split(".")
                stage = "uniform" if name == "dig" else name
                self.assertIn(stage, {m["id"] for m in MILESTONES})
                for _ in range(len(leg["points"]) + 1):
                    busy = runner.tick(api, stage, True, CAR, hired=name == "dig")
                    if runner.finish:
                        break
                    self.assertTrue(busy)
                    self.assertIsNotNone(api.target, runner.status)
                    self.assertEqual(api.moves[-1][0], mode)
                    self.assertLessEqual(math.dist(api.pos, api.target), 20 if mode == "vehicle" else 5)
                    api.arrive()
                self.assertEqual(runner.finish, leg["finish"])
                self.assertEqual(busy, runner.finish != "handoff")
                self.assertLessEqual(math.dist(api.pos, leg["points"][-1]), 1.1 if mode == "vehicle" else .45)

    def test_pause_resume_and_stage_change(self):
        api = Client("drive_shop.vehicle")
        runner = RecordedRoute()
        runner.tick(api, "drive_shop", True, CAR)
        target = api.target
        runner.tick(api, "drive_shop", False, CAR)
        self.assertEqual(api.stops, [1])
        runner.tick(api, "drive_shop", True, CAR)
        self.assertEqual(api.target, target)
        runner.tick(api, None, False, CAR)
        self.assertEqual(api.stops, [1, 2])

    def test_transfer_cancels_active_door_movement_in_either_event_order(self):
        for key, new_interior, position in (
                ("drive_shop.walk", 1, (1545.65, 416.5, 1001.04)),
                ("enter_shop.walk", 1, (1545.62, 416.5, 1001.04)),
                ("exit_shop.walk", 0, (2307.36, -1912.12, 21.85)),
                ("exit_second_shop.walk", 0, (2241.75, -1793.65, 21.76)),
                ("enter_mine.walk", 3, (522.62, 517.62, 1000.31)),
                ("exit_mine.walk", 0, (2379.09, 1668.93, 13.77))):
            events = [{"position": position}, {"interior": new_interior}]
            for first, second in (events, events[::-1]):
                with self.subTest(key=key, first=first):
                    api = Client(key)
                    runner = RecordedRoute()
                    runner.tick(api, key.split(".")[0], True, CAR)
                    self.assertIsNotNone(api.target)
                    runner.on_transfer(api, position=api.pos)
                    runner.on_transfer(api, interior=0 if new_interior else 1)
                    self.assertEqual(api.stops, [])
                    runner.on_transfer(api, **first)
                    self.assertIsNone(api.target)
                    self.assertIsNone(runner.move_id)
                    self.assertTrue(runner.tick(api, key.split(".")[0], True, CAR))
                    self.assertIsNone(api.target, "Old route resumed during the transfer")
                    runner.on_transfer(api, **second)
                    self.assertEqual(api.stops, [1])

    def test_transfer_does_not_cancel_a_new_movement_or_the_car(self):
        api = Client("drive_shop.walk")
        runner = RecordedRoute()
        runner.tick(api, "drive_shop", True, CAR)
        api.arrive()
        api.MoveToCoord(9, 8, 7, mode="walk", stop_on_dialog=True, randomization=0)
        runner.on_transfer(api, interior=1)
        self.assertEqual(api.target, (9, 8, 7))
        api = Client("drive_shop.vehicle")
        runner.tick(api, "drive_shop", True, CAR)
        runner.on_transfer(api, interior=1)
        self.assertEqual(api.stops, [])

    def test_marker_report_uses_only_a_completed_current_leg(self):
        api = Client("enter_mine.walk")
        api.session = Mock()
        api.session.connected = api.session.sync.enabled = True
        api.session.players.bot.frozen = False
        api.getbotinterior = Mock(return_value=0)
        runner = RecordedRoute()
        runner.tick(api, "enter_mine", True, CAR)
        self.assertFalse(runner.sync_marker(api))
        for _ in routes()["enter_mine.walk"]["points"]:
            api.arrive()
            runner.tick(api, "enter_mine", True, CAR)
            if runner.finish:
                break
        self.assertTrue(runner.sync_marker(api))
        runner.on_transfer(api, interior=1)
        self.assertFalse(runner.sync_marker(api))
        api.session.sync.send_player_sync.assert_called_once_with()

    def test_no_travel_from_other_spawn_or_wrong_seat(self):
        api = Client("drive_shop.vehicle")
        runner = RecordedRoute()
        runner.tick(api, "drive_shop", True, (99, 1))
        api.pos = (1, 2, 3)
        self.assertFalse(runner.tick(api, "drive_shop", True, CAR))
        api.pos = routes()["medkit_buy.walk"]["points"][0]
        api.sync = "onfoot"
        self.assertFalse(runner.tick(api, "drive_shop", True, CAR))
        self.assertFalse(api.moves)

    def test_stalled_leg_stops_once(self):
        api = Client("return_first.walk")
        clock = [0]
        runner = RecordedRoute(lambda: clock[0])
        runner.tick(api, "return_first", True, CAR)
        clock[0] += 7
        runner.tick(api, "return_first", True, CAR)
        self.assertTrue(runner.failed)
        self.assertTrue(runner.tick(api, "return_first", True, CAR))
        self.assertEqual(api.stops, [1])
        self.assertEqual(len(api.moves), 1)
