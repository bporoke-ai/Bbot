"""Replay the reported kiosk timings without a server or a Telegram account."""
import unittest
from unittest.mock import Mock, patch

from rpc_analysis import Analysis, format_analysis
from story_actions import StoryActions
from story_kiosk import KioskRun, PATH


class GuideRecovery(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.GetDialog.return_value = self.api.getbottargetposition.return_value = None
        self.api.getbotposition.return_value = PATH[-1]
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.getbotinterior.return_value = 0
        self.api.getallpickups.return_value = {}
        self.actions = StoryActions.load(levelup_story=True)
        self.run_state = KioskRun(story=True)
        self.run_state.standing_at = PATH[-1]

    def open_guide(self):
        run = self.run_state
        run.request(self.api, "interact", 2049, PATH[-1], 7.98, 2049)
        run.request(self.api, "interact", 18, PATH[-1], 11.98, 2049)
        with patch("time.monotonic", return_value=12.07):
            run.receive_guide(dict(o=1, id=23))

    def tick(self, now, ready=True, **kw):
        with patch("time.monotonic", return_value=now):
            self.actions.tick_kiosk(self.api, self.run_state, {}, [], None, ready, **kw)

    def presses(self):
        return [call.args[0] for call in self.api.pickup_interact.call_args_list]

    def test_screenshot_timing_without_close_echo(self):
        self.open_guide()
        self.tick(12.98)
        self.tick(15.97)
        self.assertEqual(self.presses(), [2049, 18])
        for t in (16, 17, 24, 50):
            self.tick(t)
        self.assertFalse(self.run_state.guide_close_confirmed)
        self.assertEqual(self.presses(), [2049, 18, 18])
        self.api.close_interface.assert_called_once_with(87)
        self.api.setbotfood.assert_not_called()
        self.assertIn("покупка не отправлена", self.actions.status)
        self.run_state.receive(dict(o=1,items=[dict(id=9,price=580,name="Сосиска в тесте")]))
        self.tick(51)
        self.tick(52)
        self.api.setbotfood.assert_called_once_with(9)

    def test_no_retry_after_moving_or_losing_control(self):
        self.open_guide()
        self.tick(12.98)
        self.tick(16, ready=False)
        self.tick(17, current=lambda: False)
        self.tick(18, blocked=True)
        self.api.getbotposition.return_value = (0, 0, 0)
        self.tick(19)
        self.api.getbotposition.return_value = PATH[-1]
        self.api.getbotinterior.return_value = 3
        self.tick(20)
        self.api.getbotinterior.return_value = 0
        self.api.getbotsyncstate.return_value = "vehicle"
        self.tick(21)
        self.assertEqual(self.presses(), [2049, 18])
        self.api.setbotfood.assert_not_called()

    def test_late_menu_or_close_wins(self):
        self.open_guide()
        self.tick(12.98)
        self.run_state.receive({"o":1, "items":[]})
        self.tick(16)
        self.run_state.receive({"c":1})
        self.tick(20)
        self.assertEqual(self.presses(), [2049, 18])
        self.api.setbotfood.assert_not_called()

    def test_no_retry_after_rejected_close(self):
        self.api.close_interface.return_value = False
        self.open_guide()
        self.tick(12.98)
        self.tick(17)
        self.assertEqual(self.presses(), [2049, 18])

    def test_offer_instead_of_gui(self):
        self.open_guide()
        self.tick(12.98)
        with patch("time.monotonic",return_value=14):
            self.run_state.receive_food_notice("Выберите что покушать в местном ларьке.")
        self.tick(16)
        self.api.setbotfood.assert_not_called()
        self.tick(17)
        self.tick(32)
        self.assertEqual(self.presses(), [2049, 18])
        self.api.setbotfood.assert_called_once_with(8)

    def test_reopened_guide_is_closed_once_more(self):
        self.open_guide()
        self.tick(12.98)
        self.tick(16)
        for t in (17, 21, 25):
            self.run_state.receive_guide({"o":1, "id":"23"})
            self.tick(t)
        self.assertEqual(self.presses(), [2049, 18, 18])
        self.assertEqual(self.api.close_interface.call_count, 2)
        self.api.setbotfood.assert_not_called()

    def test_live_bottom_button_with_interface_87(self):
        self.open_guide()
        draws = {1: ("Еда и голод",False), 2: ("Понятно",True)}
        self.api.gettextdraw.side_effect = {
            1:dict(text="Еда и голод"),2:dict(text="Понятно",x=320,y=400,selectable=True)}.get
        self.tick(12.98,draws=draws)
        self.tick(14,draws=draws)
        self.api.sendClickTextdraw.assert_called_once_with(2)
        self.api.close_interface.assert_not_called()
        self.run_state.receive_guide({"c":1})
        self.run_state.receive({"o":1,"items":[dict(id=5,name="Хот-дог",price=120)]})
        self.tick(17)
        self.api.setbotfood.assert_called_once_with(5)
        self.assertEqual(self.presses(), [2049, 18])

    def test_status_separates_delivery_from_closing(self):
        analysis = Analysis()
        analysis.quest(True)
        text = format_analysis(dict(rpc_analysis=analysis.snapshot(), story_kiosk="active",
                               story_action_status="Киоск · жду меню после повторного нажатия",
                               tutorial_transport={"packets":{"kiosk_guide_87":{"ack_at":"12:00"}}}))
        self.assertIn("Доставка запроса",text)
        self.assertIn("после повторного нажатия",text)
        self.assertNotIn("закрытие подтверждено",text)
