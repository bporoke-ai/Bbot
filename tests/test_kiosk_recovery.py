"""Replay the reported kiosk timings without a server or a Telegram account."""
import unittest
from unittest.mock import Mock, call, patch

from rpc_analysis import Analysis, format_analysis
from rakbot import kiosk_delivery_confirmed
from transport_diagnostics import TutorialTransportDiagnostics
from story_actions import StoryActions
from story_kiosk import GUIDE_CLOSE_PACKET, KioskRun, PATH
from story_log import format_story_log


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

    def assert_guide_sent_once(self):
        self.api.session.send_json.assert_called_once_with(87, {"c": 1}, packet_name=GUIDE_CLOSE_PACKET)
        self.api.close_interface.assert_not_called()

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
        self.assert_guide_sent_once()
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
        self.api.session.send_json.return_value = False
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
        self.assertEqual(self.api.session.send_json.call_args_list,
                         [call(87, {"c": 1}, packet_name=GUIDE_CLOSE_PACKET)] * 2)
        self.api.close_interface.assert_not_called()
        self.api.setbotfood.assert_not_called()

    def test_live_bottom_button_with_interface_87(self):
        self.open_guide()
        draws = {1: ("Еда и голод",False), 2: ("Понятно",True)}
        self.api.gettextdraw.side_effect = {
            1:dict(text="Еда и голод"),2:dict(text="Понятно",x=320,y=400,selectable=True)}.get
        self.tick(12.98,draws=draws)
        self.tick(14,draws=draws)
        self.api.sendClickTextdraw.assert_called_once_with(2)
        self.api.session.send_json.assert_not_called()
        self.run_state.receive_guide({"c":1})
        self.run_state.receive({"o":1,"items":[dict(id=5,name="Хот-дог",price=120)]})
        self.tick(17)
        self.api.setbotfood.assert_called_once_with(5)
        self.assertEqual(self.presses(), [2049, 18])

    def at_counter(self, draws=None):
        x, y, z = PATH[-1]
        self.api.getallpickups.return_value = {2049: dict(x=x, y=y, z=z, model_id=19132, spawn_type=23)}
        self.run_state.standing_at = None
        for t in (6.98, 7.98, 11.98):
            self.tick(t, draws=draws)
        self.assertEqual(self.presses(), [2049, 18])
        with patch("time.monotonic", return_value=12.07):
            self.run_state.receive_guide({"o": 1, "id": 23})

    def test_interface_title_new_bottom_button_and_existing_hud(self):
        self.at_counter({1: ("", True)})
        self.api.gettextdraw.side_effect = lambda i: dict(text="", x=320, y=417, selectable=True)
        for t in (12.98, 13.98):
            self.tick(t, draws={1: ("", True), 2: ("", True)})
        self.api.sendClickTextdraw.assert_called_once_with(2)
        self.api.session.send_json.assert_not_called()

    def test_preexisting_or_ambiguous_buttons_are_not_clicked(self):
        for keys in ([1], [1, 2, 3]):
            with self.subTest(keys=keys):
                self.setUp()
                self.at_counter({1: ("", True)})
                self.api.gettextdraw.side_effect = lambda i: dict(text="", x=320, y=417, selectable=True)
                self.tick(12.98, draws={i: ("", True) for i in keys})
                self.api.sendClickTextdraw.assert_not_called()
                self.assert_guide_sent_once()

    def test_uses_actual_press_position_without_old_map_target(self):
        self.open_guide()
        self.run_state.standing_at = None
        self.tick(12.98)
        self.tick(16)
        self.assertEqual(self.presses(), [2049, 18, 18])

    def test_tutorial_retries_but_does_not_order_without_menu(self):
        self.run_state = KioskRun(story=False)
        self.at_counter()
        self.api.getallpickups.return_value = {}
        for t in (12.98, 16, 20):
            self.tick(t)
        self.assertEqual(self.presses(), [2049, 18, 18])
        self.api.setbotfood.assert_not_called()

    def test_client_only_choice_is_bounded_and_cannot_duplicate(self):
        self.at_counter()
        self.api.getallpickups.return_value = {}
        for t in (12.98, 16, 19.99):
            self.tick(t)
        self.api.setbotfood.assert_not_called()
        self.tick(20)
        self.run_state.receive(dict(o=1, items=[dict(id=42, price=580, name="Сосиска в тесте")]))
        self.tick(21)
        self.tick(30)
        self.api.setbotfood.assert_called_once_with(8)

    def test_client_only_choice_refused_without_matching_evidence(self):
        for cause in ("still_present", "other_currency", "left_counter", "manual", "disabled",
                      "limit", "rejected", "expired", "unparsed", "closed", "reopened", "frozen"):
            with self.subTest(cause=cause):
                self.setUp()
                self.at_counter()
                if cause != "still_present":
                    self.api.getallpickups.return_value = {}
                self.tick(12.98)
                if cause == "rejected":
                    self.api.pickup_interact.return_value = False
                self.tick(16)
                if cause == "other_currency":
                    self.run_state.receive({"o": 1, "currency": "BC"})
                elif cause == "left_counter":
                    self.api.getbotposition.return_value = (1, 2, 3)
                elif cause == "disabled":
                    self.actions.config["food_client_choice"] = None
                elif cause == "limit":
                    self.actions.config["food_max_cost"] = 50
                elif cause == "unparsed":
                    self.run_state.menu_packets += 1
                elif cause == "closed":
                    self.run_state.receive({"c": 1})
                elif cause == "reopened":
                    self.run_state.receive_guide({"o": 1, "id": 23})
                    self.tick(17)
                self.tick(30 if cause == "expired" else 20, ready=cause != "frozen",
                          current=lambda: cause != "manual")
                self.api.setbotfood.assert_not_called()

    def test_confirmed_delivery_and_removed_counter_without_echo(self):
        trace = TutorialTransportDiagnostics()
        self.actions.kiosk_delivered = lambda pickup: kiosk_delivery_confirmed(trace, pickup)
        self.at_counter()
        self.api.getallpickups.return_value = {}
        self.tick(12.99)
        for name in ("kiosk_interact_2049", "kiosk_interact_18", "kiosk_guide_87"):
            trace.mark(name, "ack_at")
        for t in (15.98, 16, 19.98):
            self.tick(t)
        self.api.setbotfood.assert_not_called()
        self.assertIn("доставка подтверждена", self.actions.status)
        self.tick(20)
        self.tick(45)
        self.assertEqual(self.presses(), [2049, 18])
        self.api.setbotfood.assert_called_once_with(8)
        self.assertFalse(self.run_state.guide_close_confirmed)
        self.assertIn("задание не сменилось", self.actions.status)

    def test_receipts_do_not_carry_to_another_counter_or_quest(self):
        trace = TutorialTransportDiagnostics()
        trace.mark("cinematic_stop", "ack_at")
        for name in ("kiosk_interact_2049", "kiosk_interact_18", "kiosk_guide_87"):
            self.assertFalse(kiosk_delivery_confirmed(trace, 2049))
            trace.mark(name, "ack_at")
        self.assertFalse(kiosk_delivery_confirmed(trace, 2050))
        self.assertTrue(kiosk_delivery_confirmed(trace, 2049))
        trace.begin_kiosk()
        self.assertFalse(kiosk_delivery_confirmed(trace, 2049))
        self.assertEqual(list(trace.snapshot()["packets"]), ["cinematic_stop"])

    def test_confirmed_delivery_does_not_override_menu_or_position(self):
        for case in ("menu", "moved", "blocked", "reappeared", "task_changed", "closed", "unparsed"):
            with self.subTest(case=case):
                self.setUp()
                self.actions.kiosk_delivered = lambda pickup: True
                self.at_counter()
                self.api.getallpickups.return_value = {}
                self.tick(12.99)
                self.tick(16)
                if case == "menu":
                    self.run_state.receive(dict(o=1, items=[dict(id=12, price=120, name="Хот-Дог")]))
                elif case == "moved":
                    self.api.getbotposition.return_value = (0, 0, 0)
                elif case == "reappeared":
                    self.api.getallpickups.return_value = {2049: {}}
                elif case == "closed":
                    self.run_state.receive({"c": 1})
                elif case == "unparsed":
                    self.run_state.menu_packets += 1
                self.tick(20, ready=case != "blocked", current=lambda: case != "task_changed")
                if case == "menu":
                    self.api.setbotfood.assert_called_once_with(12)
                else:
                    self.api.setbotfood.assert_not_called()

    def test_old_worker_without_kiosk_summary_warns_owner(self):
        analysis = Analysis()
        analysis.quest(True)
        text = format_analysis(dict(rpc_analysis=analysis.snapshot()))
        self.assertIn("Версия игрового процесса не совпадает", text)

    def test_diagnostics_at_end_of_report(self):
        analysis = Analysis()
        analysis.quest(True)
        analysis.begin("Ларёк", "interact", 18)
        text = format_analysis(dict(rpc_analysis=analysis.snapshot(), story_kiosk="active",
            kiosk_version=4, kiosk_guide=dict(mode="Level UP", bound=True, sent=True, button=False),
            story_action_status="Киоск · персонаж отошёл от места нажатия"))
        self.assertGreater(text.index("Киоск v4"), text.index("Хронология"))
        self.assertIn("Нижняя кнопка не найдена", text)
        self.assertTrue(text.endswith("персонаж отошёл от места нажатия"))

    def test_status_separates_delivery_from_closing(self):
        analysis = Analysis()
        analysis.quest(True)
        text = format_analysis(dict(rpc_analysis=analysis.snapshot(), story_kiosk="active",
                               story_action_status="Киоск · жду меню после повторного нажатия",
                               tutorial_transport={"packets":{"kiosk_guide_87":{"ack_at":"12:00"}}}))
        self.assertIn("Доставка запроса",text)
        self.assertIn("после повторного нажатия",text)
        self.assertNotIn("закрытие подтверждено",text)

    def test_reports_show_only_the_recorded_guide_delivery(self):
        analysis = Analysis()
        analysis.quest(True)
        trace = TutorialTransportDiagnostics()
        protocol = Mock()
        trace.attach(protocol, {b"close": "kiosk_guide_87"})
        trace.mark("kiosk_guide_87", "queued_at")
        details = dict(rpc_analysis=analysis.snapshot(), kiosk_version=4,
                       story_progress={"stage_id": "kiosk"})
        for code, expected in ((None, ""), (2, "RELIABLE (2)"), (3, "RELIABLE_ORDERED (3)")):
            with self.subTest(reliability=code):
                if code is not None:
                    protocol.on_send_packet(b"data", {"entries": [
                        {"original_payload": b"close", "message_number": code, "reliability": code}]})
                details["tutorial_transport"] = trace.snapshot()
                for report in (format_analysis(details), format_story_log(1, {}, details, True)):
                    if expected:
                        self.assertIn(expected, report)
                    else:
                        self.assertNotIn("RELIABLE", report)
                    self.assertNotIn("доставка подтверждена", report)
