import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import main


class TelegramSlavaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.chat = SimpleNamespace(type="private", send_document=AsyncMock())
        self.update = SimpleNamespace(
            effective_user=SimpleNamespace(id=1),
            effective_chat=self.chat,
            callback_query=SimpleNamespace(data="test:slava", answer=AsyncMock()),
        )
        self.context = SimpleNamespace(bot_data={}, user_data={})

    async def test_existing_button_runs_one_test_and_reports_failure(self):
        host, port = "80.66.82.51", 5125
        process = Mock()
        process.poll.return_value = None
        failed = dict(
            tutorial_task="Сесть в автомобиль",
            tutorial="car_entry_failed",
            engine_log=["PRIVATE"],
            character=dict(sync="onfoot", dialog="PRIVATE"),
            test_timeline=[dict(event="car_entry", vehicle_id=7, dispatched=False, payload="PRIVATE")],
        )
        with (
            patch.dict(os.environ, {"BOT_OWNER_ID": "1", "BOT_TUTORIAL_TEST_ENDPOINT": f"{host}:{port}"}),
            patch.object(main, "show_screen", new_callable=AsyncMock),
            patch.object(main, "resource_snapshot", return_value=None),
            patch.object(main.rakbot, "random_nick", return_value="Test_User"),
            patch.object(main.rakbot, "launch", return_value=(process, None)) as launch,
            patch.object(main, "read_status", side_effect=[failed, failed, {}]),
            patch.object(main, "stop_process", new_callable=AsyncMock) as stop,
        ):
            await main.button_callback(self.update, self.context)
            await self.context.bot_data["launch_task"]
        launch.assert_called_once_with(host, port, "Test_User", "auto", None, None, True, tutorial_test=True)
        stop.assert_awaited_once()
        self.chat.send_document.assert_awaited_once()
        output = self.chat.send_document.await_args.kwargs
        self.assertIn("Сесть в автомобиль", output["caption"])
        report = json.load(output["document"])
        self.assertNotIn("PRIVATE", str(report))
        self.assertNotIn("Test_User", str(report))
        self.assertEqual(report["last_stage"], "car_entry_failed")
        self.assertEqual(report["result"], "car_entry_failed")
        self.assertFalse(report["reward_verified"])
        self.assertEqual(report["snapshots"][0]["status"]["test_timeline"][0]["vehicle_id"], 7)

    async def test_no_endpoint_no_launch(self):
        with (
            patch.dict(os.environ, {"BOT_OWNER_ID": "1", "BOT_TUTORIAL_TEST_ENDPOINT": ""}),
            patch.object(main, "show_screen", new_callable=AsyncMock) as show,
            patch.object(main.rakbot, "launch") as launch,
        ):
            await main.button_callback(self.update, self.context)
            launch.assert_not_called()
            self.assertNotIn("launch_task", self.context.bot_data)
            self.assertIn("BOT_TUTORIAL_TEST_ENDPOINT", show.await_args.args[1])

    async def report_for_exit(self, status):
        process = Mock()
        process.poll.return_value = 1
        with (
            patch.object(main, "resource_snapshot", return_value=None),
            patch.object(main.rakbot, "launch", return_value=(process, None)),
            patch.object(main, "read_status", side_effect=[status, {}, {}]),
            patch.object(main, "stop_process", new_callable=AsyncMock),
        ):
            await main.run_slava_test(
                {"bots": {}, "stop_launch": False}, self.chat, "127.0.0.1", 7777, "Test_User"
            )
        output = self.chat.send_document.await_args.kwargs
        return json.load(output["document"]), output["caption"]

    async def test_handshake_failure_survives_shutdown(self):
        failure = {"code": "handshake_timeout", "stage": "open_connection_reply"}
        report, caption = await self.report_for_exit(
            {
                "state": "handshake_timeout",
                "in_world": False,
                "tutorial": "waiting_quest",
                "failure": dict(failure, reason="PRIVATE"),
            }
        )
        self.assertEqual(report["result"], "handshake_timeout")
        self.assertEqual(report["failure"], failure)
        self.assertIn("open_connection_reply", caption)
        self.assertFalse(report["entered_world"])
        self.assertNotIn("PRIVATE", str(report))

    async def test_terminal_state_without_failure_object(self):
        report, _ = await self.report_for_exit({"state": "handshake_timeout"})
        self.assertEqual(report["result"], "handshake_timeout")
        self.assertIsNone(report["last_task"])

    async def test_prize_preview_is_not_a_credit(self):
        events = [{"event": event, "count": 1, "raw": "PRIVATE"} for event in main.SLAVA_CASE_EVENTS]
        events.extend({"event": "story_task"} for _ in range(15))
        report, _ = await self.report_for_exit({"in_world": True, "test_timeline": events})
        self.assertTrue(report["entered_world"])
        self.assertTrue(report["case_menu_seen"])
        self.assertTrue(report["case_result_seen"])
        self.assertTrue(report["reward_list_seen"])
        self.assertFalse(report["reward_verified"])
        self.assertNotIn("PRIVATE", str(report))

    async def test_gift_notifications_stop_waiting_without_claiming_inventory_change(self):
        process = Mock()
        process.poll.return_value = None
        gift = dict(stage="notified", rubles=101, level=4, xp=9)
        status = {"in_world": True, "tutorial_gift": dict(gift, raw="PRIVATE")}
        with (
            patch.object(main, "resource_snapshot", return_value=None),
            patch.object(main.rakbot, "launch", return_value=(process, None)),
            patch.object(main, "read_status", side_effect=[status, {}, {}]),
            patch.object(main, "stop_process", new_callable=AsyncMock) as stop,
        ):
            await main.run_slava_test(
                {"bots": {}, "stop_launch": False}, self.chat, "127.0.0.1", 7777, "Test_User"
            )
        stop.assert_awaited_once()
        output = self.chat.send_document.await_args.kwargs
        report = json.load(output["document"])
        self.assertEqual(report["result"], "gift_notifications_seen")
        self.assertEqual(report["tutorial_gift"], gift)
        self.assertNotIn("PRIVATE", str(report))
        self.assertFalse(report["reward_verified"])
        self.assertIn("101 руб.", output["caption"])
        self.assertIn("не проверено", output["caption"])

    async def test_partial_gift_evidence_does_not_report_amount(self):
        report, caption = await self.report_for_exit(
            {"tutorial_gift": dict(stage="preview", rubles=123, level=2, xp=5)}
        )
        self.assertEqual(report["tutorial_gift"], {"stage": "preview"})
        self.assertNotIn("123 руб.", caption)
        self.assertFalse(report["reward_verified"])

    async def test_report_distinguishes_shift_receipt_from_gift(self):
        fields = {"fuel_liters": 37, "fuel_cost": 0, "shift_rubles": 160, "ore_delivered_kg": 10}
        report, caption = await self.report_for_exit(
            {"tutorial_work": dict(fields, raw="PRIVATE", shop_repair_requested="PRIVATE")}
        )
        self.assertEqual(report["tutorial_work"], fields)
        self.assertIn("37 л", caption)
        self.assertIn("160 руб.", caption)
        self.assertNotIn("PRIVATE", str(report))
        self.assertFalse(report["reward_verified"])

    async def test_last_task_and_wait_for_input_survive_hidden_panel(self):
        report, caption = await self.report_for_exit(
            {
                "last_tutorial_task": "Переодеться в рабочую форму",
                "tutorial": "mine_wait_input",
                "tutorial_task": None,
                "tutorial_work": {"mine_scale": 100, "mine_target": 100},
            }
        )
        self.assertIn("Переодеться в рабочую форму", caption)
        self.assertEqual(report["last_stage"], "mine_wait_input")
        self.assertNotIn("ore_delivered_kg", report["tutorial_work"])

    async def test_no_parallel_test_during_active_game(self):
        self.context.bot_data["bots"] = {1: {"process": SimpleNamespace(poll=lambda: None)}}
        with (
            patch.dict(os.environ, {"BOT_OWNER_ID": "1", "BOT_TUTORIAL_TEST_ENDPOINT": "80.66.82.51:5125"}),
            patch.object(main, "show_screen", new_callable=AsyncMock) as show,
            patch.object(main.rakbot, "launch") as launch,
        ):
            await main.button_callback(self.update, self.context)
        launch.assert_not_called()
        self.assertNotIn("launch_task", self.context.bot_data)
        self.assertIn("остановите", show.await_args.args[1])

    def test_reports_do_not_conflate_gift_with_other_receipts(self):
        data = {
            "last_tutorial_task": "Вернуться к Дяде Славе",
            "tutorial": "mine_wait_input",
            "tutorial_work": {"fuel_liters": 107, "fuel_cost": 0, "ore_delivered_kg": 17, "shift_rubles": 250},
            "tutorial_gift": {"stage": "preview", "rubles": 20000},
        }
        for text in (main.tutorial_summary(data, True), main.format_story_log(1, {"online": True}, data, True)):
            self.assertIn("Последнее задание", text)
            self.assertIn("Вернуться к Дяде Славе", text)
            self.assertIn("107 л за 0 руб.", text)
            self.assertIn("17 кг", text)
            self.assertIn("250 руб.", text)
            self.assertIn("выдача не подтверждена", text)
            self.assertNotIn("20000", text)

    def test_local_test_does_not_override_explicitly_configured_endpoint(self):
        with (
            patch.dict(os.environ, {"BOT_TUTORIAL_TEST_ENDPOINT": "80.66.82.51:5125"}),
            patch.object(main.rakbot, "prepare_engine") as prepare,
        ):
            for mode, tutorial, proxy, host in (
                ("auto", True, None, "80.66.82.52"),
                ("existing", True, None, "80.66.82.51"),
                ("auto", False, None, "80.66.82.51"),
                ("auto", True, "proxy", "80.66.82.51"),
            ):
                with self.subTest(mode=mode, tutorial=tutorial, host=host, proxy=proxy):
                    with self.assertRaises(ValueError):
                        main.rakbot.launch(
                            host, 5125, "Test_User", mode, proxy=proxy, tutorial=tutorial, tutorial_test=True
                        )
            prepare.assert_not_called()
