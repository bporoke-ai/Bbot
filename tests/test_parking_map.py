import unittest
from tutorial import parking_map_target, parking_interaction_ready


class ParkingMapTests(unittest.TestCase):
    def setUp(self):
        self.task = "Подойти к парковке автомобилей"
        self.origin = (2749.426, -2441.769, 21.813)
        self.point = (2747.909, -2424.072, 21.828)
        self.icons = {0: {"position": self.point, "type": 85, "style": 0}}

    def target(self, icons=None, task=None, pos=None, sync="onfoot", frozen=False):
        return parking_map_target(task or self.task, self.icons if icons is None else icons,
                                  pos or self.origin, sync, frozen, self.origin)

    def test_live_marker_without_checkpoint(self):
        self.assertEqual(self.target(), self.point)

    def test_reject_stale_npc_marker(self):
        self.assertIsNone(self.target({0: {"position": (self.origin[0]+2, *self.origin[1:]), "type": 85, "style": 0}}))

    def test_reject_ambiguous_marker(self):
        self.assertIsNone(self.target(dict(self.icons, other={"position": (2750, -2420, 21.8), "type": 85, "style": 0})))

    def test_reject_wrong_task_or_state(self):
        self.assertIsNone(self.target(task="Вернуться к дяде Славе"))
        self.assertIsNone(self.target(frozen=True))
        self.assertIsNone(self.target(sync="incar"))
        self.assertIsNone(self.target(pos=(0, 0, 0)))
        self.assertIsNone(self.target(pos=self.point))

    def test_interaction_requires_arrival_and_correct_task(self):
        self.assertTrue(parking_interaction_ready(self.task, self.icons, self.point, self.origin))
        self.assertFalse(parking_interaction_ready(self.task, self.icons, self.origin, self.origin))
        self.assertFalse(parking_interaction_ready("Вернуться к дяде Славе", self.icons, self.point, self.origin))
        self.assertFalse(parking_interaction_ready(self.task, {}, self.point, self.origin))
        self.assertFalse(parking_interaction_ready(self.task, self.icons, self.point, self.point))

    def test_reject_missing_or_invalid_marker(self):
        self.assertIsNone(self.target({}))
        self.assertIsNone(self.target({0: {"position": (float("nan"), 0, 0), "type": 85, "style": 0}}))
        self.assertIsNone(self.target({0: {"position": self.point, "type": 84, "style": 0}}))


if __name__ == "__main__":
    unittest.main()
