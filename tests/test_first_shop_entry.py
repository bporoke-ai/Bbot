import unittest
from story_route import (FIRST_SHOP_ROUTE, FIRST_SHOP_ENTRANCE, FIRST_SHOP_FOOT_ROUTE, FirstShopEntry,
                         first_shop_entry_task, first_shop_entry_marker)


class FirstShopEntryTests(unittest.TestCase):
    def setUp(self):
        self.park = FIRST_SHOP_ROUTE[-1]
        self.marker = {"position": FIRST_SHOP_ENTRANCE, "type": 85, "style": 0}

    def test_exact_entry_task(self):
        self.assertTrue(first_shop_entry_task("Войти в магазин «24/7»"))
        self.assertTrue(first_shop_entry_task("Войдите в магазин 24/7"))
        self.assertFalse(first_shop_entry_task("Выйти из магазина 24/7"))

    def test_gps_only_near_door(self):
        self.assertEqual(first_shop_entry_marker({0:self.marker}, self.park), FIRST_SHOP_ENTRANCE)
        self.assertIsNone(first_shop_entry_marker({0:dict(self.marker, position=self.park)}, self.park))
        self.assertIsNone(first_shop_entry_marker({0:dict(self.marker, type=1)}, self.park))
        self.assertIsNone(first_shop_entry_marker({0:self.marker}, (0,0,0)))
        self.assertIsNone(first_shop_entry_marker({}, self.park))

    def test_ambiguous_marker(self):
        x,y,z = FIRST_SHOP_ENTRANCE
        self.assertIsNone(first_shop_entry_marker({0:self.marker,1:dict(self.marker,position=(x+1,y,z))}, self.park))

    def test_recorded_foot_route(self):
        entry = FirstShopEntry()
        self.assertTrue(entry.begin(self.park, 0))
        position = self.park
        for target in FIRST_SHOP_FOOT_ROUTE:
            self.assertEqual(entry.fallback_point(position), target)
            position = target
        self.assertIsNone(entry.fallback_point(position))
        self.assertEqual(entry.foot_index, len(FIRST_SHOP_FOOT_ROUTE))

    def test_foot_route_rejects_wrong_location(self):
        entry = FirstShopEntry()
        self.assertIsNone(entry.fallback_point(self.park))
        entry.begin(self.park, 0)
        self.assertIsNone(entry.fallback_point((0,0,0)))

    def test_parking_then_exit_timing(self):
        entry = FirstShopEntry()
        self.assertTrue(entry.begin(self.park, 0))
        self.assertFalse(entry.parking_ready(10.0, False))
        self.assertFalse(entry.parking_ready(11.9, False))
        self.assertTrue(entry.parking_ready(12.0, False))
        self.assertFalse(entry.parking_ready(12.1, True))
        self.assertFalse(entry.parking_ready(12.2, False))
        entry.exit_at = 15.0
        self.assertFalse(entry.foot_ready(15.9))
        self.assertTrue(entry.foot_ready(16.0))

    def test_progress_reply_requires_live_matching_notification(self):
        entry = FirstShopEntry()
        progress = {"o": 1, "t": 3, "i": "Прогресс сохранен", "d": 3, "s": -1, "b": 0}
        self.assertFalse(entry.observe_progress(progress, 10.0))
        self.assertTrue(entry.begin(self.park, 0))
        self.assertFalse(entry.observe_progress(dict(progress, i="Цель изменена"), 10.0))
        self.assertFalse(entry.observe_progress(dict(progress, b="0"), 10.0))
        self.assertIsNone(entry.progress_reply(100.0))
        self.assertTrue(entry.observe_progress(progress, 10.0))
        self.assertFalse(entry.observe_progress(progress, 10.1))
        self.assertIsNone(entry.progress_reply(11.8))
        self.assertEqual(entry.progress_reply(11.9), {"b": 0, "s": -1, "t": 1})
        entry.progress_sent = True
        self.assertIsNone(entry.progress_reply(100.0))

    def test_interior_transition(self):
        entry = FirstShopEntry()
        self.assertFalse(entry.begin((0,0,0), 0))
        self.assertTrue(entry.begin(self.park, 0))
        self.assertFalse(entry.entered(0))
        self.assertTrue(entry.entered(17))
        entry.reset()
        self.assertFalse(entry.entered(17))


if __name__ == "__main__":
    unittest.main()
