import unittest
from story_live import slava_car_task, slava_car_candidate, return_car_task, return_car_candidate


class SlavaCarTests(unittest.TestCase):
    def setUp(self):
        self.task = 'Сесть в “ласточку” дяди Славы'
        self.position = (100., 100., 20.)
        self.car = {17: {'x': 103., 'y': 101., 'z': 20.}}

    def test_exact_task(self):
        self.assertTrue(slava_car_task(self.task))
        self.assertTrue(slava_car_task('Сесть в «ласточку» дяди Славы'))
        self.assertFalse(slava_car_task('Сесть в автомобиль'))

    def test_unique_vehicle(self):
        self.assertEqual(slava_car_candidate(self.task, self.car, self.position), (17, (103., 101., 20.)))

    def test_ambiguous(self):
        self.assertIsNone(slava_car_candidate(self.task, dict(self.car, **{}) | {18: {'x': 104., 'y': 101., 'z': 20.}}, self.position))

    def test_absent_far_invalid(self):
        for cars in ({}, {17: {'x': 200., 'y': 100., 'z': 20.}}, {17: {'x': float('nan'), 'y': 100., 'z': 20.}}):
            self.assertIsNone(slava_car_candidate(self.task, cars, self.position))

    def test_return_car_uses_live_marker_and_assigned_id(self):
        task = "Сесть в автомобиль"
        icons = {0: {"position": (103., 101., 20.), "type": 85, "style": 0}}
        cars = self.car | {18: {"x": 104., "y": 101., "z": 20.}, 19: {"x": 130., "y": 100., "z": 20.}}
        self.assertTrue(return_car_task(task))
        self.assertEqual(return_car_candidate(task, cars, self.position, icons, 17), (17, (103., 101., 20.)))
        self.assertIsNone(return_car_candidate(task, cars, self.position, icons))
        self.assertIsNone(return_car_candidate(task, cars, self.position, icons, 19))
        self.assertIsNone(return_car_candidate(task, cars, self.position, {}, 17))
        self.assertEqual(return_car_candidate(task, self.car, self.position, icons), (17, (103., 101., 20.)))

    def test_only_car_without_marker_or_saved_rental(self):
        for task in ("Сесть в автомобиль", "Сядьте в автомобиль"):
            for old_id in (None, 42, 17):
                with self.subTest(task=task, old_id=old_id):
                    self.assertEqual(return_car_candidate(task, self.car, self.position, {}, old_id),
                                     (17, (103., 101., 20.)))

    def test_stream_refresh_and_stale_gps(self):
        task = "Сесть в автомобиль"
        stale = {0: dict(type=85, style=0, position=(130, 100, 20))}
        for missing in (None, {}, {11: dict(x=90, y=100, z=40)}):
            self.assertIsNone(return_car_candidate(task, missing, self.position, stale, 11))
        self.assertEqual(return_car_candidate(task, self.car, self.position, stale, 11)[0], 17)
        self.assertIsNone(return_car_candidate("Купить аптечку", self.car, self.position, {}, 17))

    def test_no_guess_between_two_cars_without_marker(self):
        cars = self.car | {18: dict(x=101, y=100, z=20)}
        self.assertIsNone(return_car_candidate("Сесть в автомобиль", cars, self.position, {}, None))

    def test_wrong_task(self):
        self.assertIsNone(slava_car_candidate('Подойти к парковке автомобилей', self.car, self.position))


if __name__ == '__main__':
    unittest.main()
