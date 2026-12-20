import unittest
from story_route import FIRST_SHOP_ROUTE, CALL_GATE_INDEX, FirstShopDrive, first_shop_task, slava_call_type


class FirstShopDriveTests(unittest.TestCase):
    def test_exact_task(self):
        self.assertTrue(first_shop_task('Отправиться в магазин «24/7»'))
        self.assertTrue(first_shop_task('Отправьтесь в магазин 24/7'))
        self.assertFalse(first_shop_task('Войти в магазин 24/7'))

    def test_full_path(self):
        route = FirstShopDrive()
        position = FIRST_SHOP_ROUTE[0]
        for index, target in enumerate(FIRST_SHOP_ROUTE[1:], 1):
            if index == CALL_GATE_INDEX + 1:
                self.assertIsNone(route.next_point(position, False))
                self.assertTrue(route.waiting_call)
                route.observe_call({'o': 1, 'h': 'Дядя Слава', 'b': 'Ответить', 't': 2})
                self.assertEqual(route.call_type, 2)
                route.call_answered = True
                self.assertTrue(route.waiting_call)
                route.observe_quest('Отправиться в магазин 24/7')
                self.assertFalse(route.waiting_call)
            self.assertEqual(route.next_point(position, False), target)
            self.assertIsNone(route.next_point(position, True))
            position = target
        self.assertIsNone(route.next_point(position, False))
        self.assertTrue(route.done)

    def test_call_requires_actual_header_and_button(self):
        self.assertEqual(slava_call_type({'o': 1, 'h': 'Дядя Слава', 'b': 'Ответить', 't': 2}), 2)
        self.assertIsNone(slava_call_type({'o': 1, 'h': 'Другой игрок', 'b': 'Ответить', 't': 2}))
        self.assertIsNone(slava_call_type({'o': 1, 'h': 'Дядя Слава', 'b': 'Отклонить', 't': 2}))

    def test_instruction_and_new_destination(self):
        route = FirstShopDrive()
        self.assertFalse(route.observe_instruction('Езжай в магазин 24/7'))
        self.assertFalse(route.observe_destination(FIRST_SHOP_ROUTE[-1]))
        route.call_answered = True
        self.assertFalse(route.observe_instruction('Не езжай в магазин'))
        self.assertFalse(route.observe_instruction('Привет'))
        self.assertTrue(route.observe_instruction('Теперь езжай в магазин 24/7'))
        self.assertTrue(route.call_confirmed)
        route.reset()
        route.call_answered = True
        self.assertFalse(route.observe_destination(FIRST_SHOP_ROUTE[0]))
        self.assertTrue(route.observe_destination(FIRST_SHOP_ROUTE[-1]))

    def test_observed_call_line_resumes_and_times_close(self):
        route = FirstShopDrive()
        route.call_answered = True
        route.hud_hidden = True
        line = 'Дядя Слава: Алло! Эй, забыл сказать. Аккуратней там за рулем. Чтоб ни царапины.'
        self.assertTrue(route.observe_instruction(line, 9.0, 100.0))
        self.assertFalse(route.waiting_call)
        self.assertFalse(route.needs_line_close(108.9))
        self.assertTrue(route.needs_line_close(109.0))
        route.line_close_sent = True
        self.assertFalse(route.needs_line_close(120.0))

    def test_finish_line_uses_recorded_completion_value(self):
        from unittest.mock import Mock
        from story_route import finish_call_line
        session = Mock()
        session.send_json.return_value = True
        self.assertTrue(finish_call_line(session))
        session.send_json.assert_called_once_with(114, {"c": 1}, packet_name="interface_npc_dialog_response")
        session.send_json.return_value = False
        self.assertFalse(finish_call_line(session))

    def test_quest_must_be_reopened_after_line_completion(self):
        route = FirstShopDrive()
        route.call_answered = True
        self.assertFalse(route.observe_quest("Отправиться в магазин 24/7"))
        self.assertFalse(route.call_quest_restored)
        route.line_close_sent = True
        self.assertFalse(route.observe_quest("Купить аптечку"))
        self.assertTrue(route.observe_quest("Отправиться в магазин 24/7"))
        self.assertTrue(route.call_quest_restored)
        self.assertFalse(route.observe_quest("Отправиться в магазин 24/7"))

    def test_parking_marker_does_not_target_door(self):
        from story_route import FIRST_SHOP_ENTRANCE, first_shop_parking_marker
        park = FIRST_SHOP_ROUTE[-1]
        self.assertEqual(first_shop_parking_marker({0: {"position": park, "type": 85, "style": 0}}, park), park)
        self.assertIsNone(first_shop_parking_marker({0: {"position": FIRST_SHOP_ENTRANCE, "type": 85, "style": 0}}, park))

    def test_close_is_not_confirmation(self):
        route = FirstShopDrive()
        route.call_answered = True
        route.observe_call({'c': 1})
        self.assertTrue(route.call_closed)
        self.assertTrue(route.waiting_call)

    def test_wrong_spawn(self):
        route = FirstShopDrive()
        self.assertIsNone(route.next_point((0, 0, 0), False))
        self.assertEqual(route.failed, 'wrong_spawn')

    def test_stopped_before_arrival(self):
        route = FirstShopDrive()
        position = FIRST_SHOP_ROUTE[0]
        route.next_point(position, False)
        self.assertIsNone(route.next_point(position, False))
        self.assertEqual(route.failed, 'waypoint_not_reached')


if __name__ == '__main__':
    unittest.main()
