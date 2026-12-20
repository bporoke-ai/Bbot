"""Bbot menu choices, button and retry regressions."""

import unittest
from unittest.mock import Mock, patch

from story_actions import StoryActions
from story_kiosk import KioskRun

FOOD = [dict(name="Хот-Дог", id=21, price=120), dict(name="Сосиска в тесте", id=42, price=580)]


class KioskMenuTests(unittest.TestCase):
    def test_levelup_kiosk(self):
        for body, expected in [
            (dict(items=FOOD), 42),
            (dict(items=[dict(FOOD[0], price=1200)]), 21),
            (dict(currency="BC", items=FOOD), None),
            (dict(items=[dict(FOOD[0], donate=True)]), None),
            (dict(items=[]), None),
            ({}, 8),
        ]:
            api = Mock()
            api.GetDialog.return_value = None
            run, actions = KioskRun(), StoryActions.load(levelup_story=True)
            run.receive(dict(body, o=1))
            run.opened_at -= 4
            for _ in range(2):
                actions.tick_kiosk(api, run, {}, [], None, True)
            if expected:
                api.setbotfood.assert_called_once_with(expected)
            else:
                api.setbotfood.assert_not_called()

    def test_bottom_button_requires_live_food_title_and_unique_control(self):
        for title, keys, expected in [
            ("Еда и голод", [4], True),
            ("Магазин", [4], False),
            ("Еда и голод", [4, 5], False),
        ]:
            api = Mock()
            api.GetDialog.return_value = None
            live = {2: dict(text=title), **{k: dict(x=320, y=412, selectable=True, text="") for k in keys}}
            api.gettextdraw.side_effect = live.get
            draws = {2: ("Еда и голод", False), **{k: ("", True) for k in keys}}
            run, actions = KioskRun(), StoryActions.load(levelup_story=True)
            for _ in range(2):
                actions.tick_kiosk(api, run, {}, [], None, False, draws=draws)
            if expected:
                api.sendClickTextdraw.assert_called_once_with(4)
            else:
                api.sendClickTextdraw.assert_not_called()
            api.setbotfood.assert_not_called()

    def test_retry_only_after_close_at_live_counter(self):
        api = Mock()
        api.GetDialog.return_value = api.getbottargetposition.return_value = None
        api.getbotposition.return_value = (1, 2, 3)
        api.getbotsyncstate.return_value = "onfoot"
        api.getallpickups.return_value = {14: dict(x=1, y=2, z=3)}
        run, actions = KioskRun(), StoryActions.load(levelup_story=True)
        run.standing_at, run.last_pickup, run.last_button = (1, 2, 3), 14, 18
        run.receive_guide(dict(o=1, id=23))
        with patch("time.monotonic", return_value=1):
            actions.tick_kiosk(api, run, {}, [], None, True)
        self.assertIsNone(run.retry_menu(api, 5))
        run.receive_guide(dict(c=1))
        for now in (3, 5, 9, 15):
            with patch("time.monotonic", return_value=now):
                actions.tick_kiosk(api, run, {}, [], None, True)
        api.pickup_interact.assert_called_once_with(18)
        api.setbotfood.assert_not_called()
        run.receive(dict(o=1, items=FOOD))
        actions.tick_kiosk(api, run, {}, [], None, True)
        api.setbotfood.assert_called_once_with(42)

    def test_food_only_game_currency_once(self):
        api = Mock()
        actions = StoryActions()
        menu = [
            {"name": "Хот-дог", "id": 9, "price": 40, "currency": "RUB_GAME"},
            {"name": "Чай", "id": 2, "price": 5, "currency": "RUB_GAME"},
            {"name": "Пирожок", "id": 3, "price": 1, "currency": "BC"},
        ]
        actions.tick_food(api, "kiosk", menu)
        actions.tick_food(api, "kiosk", menu)
        api.setbotfood.assert_called_once_with(9)
