"""Offline checks for the native story garage and voiced calls."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from story_guard import MILESTONES, StoryGuard
from story_interfaces import StoryMenus
from story_styling import GARAGE, TutorialGarage


IDS = SimpleNamespace(NOTIFICATION=13, CALL_NOTIFICATION=65, DIALOG_NPC=114,
                      INVENTORY=33, REWARD=74, CASES=73, SHOP_FOOD=3)
PROGRESS = dict(o=1, t=3, s=-1, b=0, i="Прогресс сохранён")
PHONE = dict(o=1, h="Дядя Слава", b="Ответить", t=2)


class GarageTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.getbotinterior.return_value = 1
        self.api.getbottargetposition.return_value = None
        self.garage = TutorialGarage()

    def tick(self, now=4):
        return self.garage.tick(self.api, now, lambda: True)

    def test_arrival_needs_progress_near_garage_as_driver(self):
        for data, pos, driver in [(PROGRESS, (0, 0, 0), True), (PROGRESS, GARAGE, False),
                                  (dict(PROGRESS, i="Цель изменена"), GARAGE, True)]:
            self.garage.progress(data, pos, driver)
            self.garage.palette({"o": 1}, 0)
            self.tick()
            self.assertFalse(self.garage.arrived)
        self.api.session.send_json.assert_not_called()

    def test_block_paid_unknown_and_unavailable_even_on_duplicate(self):
        for extra in (dict(price=1), dict(cost="?"), dict(total=None), dict(menu=dict(price=2)),
                      dict(colors=[dict(rgb=[255, 255, 255])]), dict(premium=True),
                      dict(colors=[dict(rgb=[0, 0, 0], price=1)]), dict(currency="USD")):
            with self.subTest(extra=extra):
                self.garage.progress(PROGRESS, GARAGE, True)
                self.garage.palette(dict(o=1, **extra), 0)
                self.garage.palette(dict(o=1), 1)
                self.assertIn("цена", self.tick())
                self.garage.palette(dict(c=1), 5)
        self.api.session.send_json.assert_not_called()

    def test_wait_interior_close_or_changed_task_cancels_pending_action(self):
        self.garage.progress(PROGRESS, GARAGE, True)
        self.garage.palette(dict(o=1), 0)
        self.tick(2.5)
        self.api.getbotinterior.return_value = 0
        self.tick()
        self.api.getbotinterior.return_value = 1
        self.garage.tick(self.api, 5, lambda: False)
        self.garage.palette(dict(c=1), 6)
        self.tick(7)
        self.assertFalse(self.garage.closed)
        self.api.session.send_json.assert_not_called()

    def test_declined_request_does_not_repeat_or_authorize_call(self):
        menus = StoryMenus()
        menus.enter("drive_style")
        self.garage = menus.garage
        self.garage.progress(PROGRESS, GARAGE, True)
        self.garage.palette(dict(o=1, m=500, colors=[dict(rgb=[0, 0, 0], price=0)]), 0)
        self.api.session.send_json.return_value = False
        self.tick()
        menus.receive(28, dict(c=1), IDS)
        menus.receive(65, PHONE, IDS)
        self.assertIn("отклонил", self.tick(10))
        self.api.session.send_json.assert_called_once()
        self.assertIsNone(menus.next_prompt(0))

    def test_lines_are_timed_ordered_and_cleared_by_stage_change(self):
        menus = StoryMenus()
        for stage, text in [("drive_shop", "Аккуратней там за рулём"),
                            ("enter_style_car", "Алло! Ну что там, жить будешь?"),
                            ("drive_style", "Цвет посолидней подбери")]:
            menus.enter(stage)
            if stage != "drive_style":
                menus.receive(65, PHONE, IDS)
                call = menus.next_prompt(0)
                call.sent = True
                menus.sent_prompt(call)
            data = dict(o=1, d=3, t="Дядя Слава: " + text)
            with patch("time.monotonic", return_value=10):
                for bad in [dict(data, d=True), dict(data, t="Дядя Слава: мокрый асфальт")]:
                    menus.receive(114, bad, IDS)
                    self.assertNotIn("line", menus.prompts)
                menus.receive(114, data, IDS)
                self.assertIsNone(menus.next_prompt(0))
            with patch("time.monotonic", return_value=13):
                menus.receive(114, data, IDS)
                prompt = menus.next_prompt(0)
                self.assertEqual(prompt.kind, "line")
                prompt.sent = True
                menus.sent_prompt(prompt)
                menus.receive(114, data, IDS)
                self.assertIsNone(menus.next_prompt(0))
        menus.enter("drive_fuel")
        self.assertFalse(menus.line_counts)
        self.assertFalse(menus.garage.arrived)

    def test_calls_after_fuel_and_second_shop(self):
        menus = StoryMenus()
        for stage, lines in [
                ("leave_fuel", ("Алло! Ну что, на месте? И даже толкать не пришлось?",
                                "Тогда канистру прикупи, чтобы больше так не облажаться.",
                                "А, и ремонтный набор не забудь! Знаю я вас, лихачей.")),
                ("enter_second_car", ("Алло! Слушай, а как у тебя с деньгами? На меня не рассчитывай.",
                                      "Вот что, если хочешь заработать — езжай к шахте."))]:
            menus.enter(stage)
            def receive(text):
                menus.receive(114, dict(o=1, d=4, t="Дядя Слава: " + text), IDS)
            receive(lines[0])
            self.assertNotIn("line", menus.prompts)
            menus.receive(65, dict(PHONE, s="Нажмите 'Ответить' для ответа на звонок дяди Славы."), IDS)
            phone = menus.next_prompt()
            phone.sent = True
            menus.sent_prompt(phone)
            receive(lines[-1])
            self.assertNotIn("line", menus.prompts)
            with patch("time.monotonic", return_value=10) as clock:
                for i, text in enumerate(lines):
                    receive(text)
                    clock.return_value += 3
                    self.assertIsNone(menus.next_prompt())
                    clock.return_value += 1
                    prompt = menus.next_prompt()
                    self.assertEqual(prompt.values, (stage, i))
                    prompt.sent = True
                    menus.sent_prompt(prompt)
                    receive(text)
                    self.assertIsNone(menus.next_prompt())

    def test_reference_task_variants_still_require_previous_milestone(self):
        guard = StoryGuard()
        guard.observe("Отправьтесь в стайлинг центр")
        self.assertFalse(guard.allowed)
        for stage in MILESTONES[:8]:
            guard.observe(stage["task"])
        for task, stage in [("Выйти из магазина «24/7»", "exit_shop"),
                            ("Сесть в автомобиль", "enter_style_car"),
                            ("Отправьтесь в Стайлинг–центр", "drive_style")]:
            guard.observe(task)
            self.assertTrue(guard.allowed)
            self.assertEqual(guard.snapshot()["stage_id"], stage)
