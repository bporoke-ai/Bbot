import unittest
from unittest.mock import Mock, patch

from game_interaction import InteractionReply, format_interaction_reply, nearby_interaction_points


class InteractionTests(unittest.TestCase):
    def test_one_button_can_receive_multiple_windows(self):
        reply = InteractionReply()
        reply.start(18, "Управление", "interact")
        reply.observe_json(87, {"o": 1, "id": 23}, "", str)
        reply.observe_json(87, {"c": 1}, "", str)
        reply.observe_json(3, {"o": 1, "items": []}, "Меню еды", str)
        reply.observe("dialog", 41, "открытие", "Расчёт")
        reply.observe("textdraw", 12, "кнопка", "Выход")
        snapshot = reply.snapshot()
        self.assertEqual(snapshot["state"], "received")
        self.assertEqual([event["id"] for event in snapshot["events"]], [87, 87, 3, 41, 12])
        self.assertIn("Меню еды", format_interaction_reply(snapshot))

    def test_unknown_values_are_omitted_and_parsing_is_visible(self):
        reply = InteractionReply()
        reply.start(18, "Управление", "interact")
        reply.observe_wire(75, 55)
        reply.observe_wire(88, 41)
        reply.observe_json(88, {"o": 1, "title": "private-value", "data": "private-value"}, None, str)
        rendered = format_interaction_reply(reply.snapshot())
        self.assertIn("ID 75", rendered)
        self.assertIn("движок не разобрал", rendered)
        self.assertIn("ID 88", rendered)
        self.assertNotIn("private-value", rendered)

    def test_old_events_and_background_messages_do_not_open_a_menu(self):
        reply = InteractionReply()
        reply.observe("dialog", 1, "открытие", "Старый диалог")
        with patch("time.monotonic", return_value=0):
            reply.start(18, "Управление", "interact")
            reply.observe_json(13, {"o": 1}, "Уведомление", str, background=True)
            self.assertEqual(reply.snapshot()["state"], "waiting")
        with patch("time.monotonic", return_value=13):
            reply.observe("dialog", 2, "открытие", "Опоздавшее окно")
            self.assertEqual(reply.snapshot()["state"], "timeout")
        self.assertEqual([event["id"] for event in reply.snapshot()["events"]], [13])

    def test_nearby_points_are_checked_against_current_coordinates(self):
        api = Mock()
        api.getbotposition.return_value = (4, 4, 0)
        api.getallpickups.return_value = {
            13: dict(x=4, y=4, z=3),
            25: dict(x=5, y=4, z=0),
            27: dict(x=4.5, y=4, z=0),
            99: dict(x=40, y=4, z=0),
            -1: dict(x=4, y=4, z=0),
        }
        self.assertEqual(nearby_interaction_points(api),
                         [{"id": 27, "distance": .5}, {"id": 25, "distance": 1.0}])

    def test_manual_result_is_reset_for_next_press(self):
        reply = InteractionReply()
        first = reply.start(18, "Управление", "interact")
        reply.observe("npc", 63, "диалог", "Первая точка")
        reply.start(99, "Управление", "interact")
        reply.fail(first, "Старый запрос")
        self.assertEqual(reply.snapshot()["id"], 99)
        self.assertEqual(reply.snapshot()["state"], "waiting")
        self.assertEqual(reply.snapshot()["events"], [])
