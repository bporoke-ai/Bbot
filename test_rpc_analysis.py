"""Offline tests. Uses RakBbot's own parsers and decision logic with a mock API."""
import ast
import asyncio
import inspect
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, AsyncMock, patch

from rpc_analysis import Analysis, format_analysis, GUIDE, NOTICE, DIALOG
from story_actions import StoryActions
from story_kiosk import KioskRun, FOOD_GUIDE_ID, GUIDE_CLOSE_PACKET, KIOSK_GUIDE_INTERFACE as GI
from tutorial import KIOSK_TASK

ROOT = Path(__file__).resolve().parent
IDS = NS(AUTH=910, PASSWORD=911, SPAWN_SELECT=912, NOTIFICATION=920, DIALOG_MENU=921,
         NPC_DIALOG=922, DIALOG_NPC=923, SHOP_FOOD=930, CASES=931, INVENTORY=932,
         CINEMATIC=933, REWARD=934, QUEST_TASK=935, CALL_NOTIFICATION=936)


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.a = Analysis(lambda: self.now)
        self.run = KioskRun()
        self.actions = StoryActions()
        self.actions.analysis = self.a
        self.api = Mock()
        self.api.GetDialog.return_value = None
        self.a.quest(True)
        self.a.finish(self.a.begin("Ларёк", "interact", 1), True)

    def show(self):
        return format_analysis(json.loads(json.dumps({"rpc_analysis": self.a.snapshot()})))

    def ui(self, ui, **data):
        self.a.packet(ui, IDS)
        handlers = {GI: self.run.receive_guide, IDS.NOTIFICATION: self.run.receive_notification,
                    IDS.SHOP_FOOD: self.run.receive}
        if ui in handlers:
            handlers[ui](data)
        self.a.ui(ui, data, IDS, self.run)

    def tick(self):
        self.actions.tick_kiosk(self.api, self.run, {}, [], None, True)

    def test_guide_and_menu(self):
        self.ui(GI, o=1, id=FOOD_GUIDE_ID)
        self.tick()
        self.api.session.send_json.assert_called_once_with(GI, {"c": 1}, packet_name=GUIDE_CLOSE_PACKET)
        self.assertNotIn("закрытие подтверждено", self.show())
        self.ui(GI, c=1)
        self.assertEqual(self.a.hints[GUIDE], "закрытие подтверждено")
        self.ui(IDS.SHOP_FOOD, o=1)
        self.assertIn("список ещё не получен", self.show())
        self.ui(IDS.SHOP_FOOD, items=[{}, {}])
        self.assertIn("строк в списке — 2", self.show())
        self.ui(IDS.SHOP_FOOD, c=1)
        self.assertIn("меню закрыто", self.show())

    def test_notification_without_guide(self):
        self.ui(IDS.NOTIFICATION, o=1, i="Еда и голод. Инвентарь", k="Понятно", t=1, s=2, b=3)
        self.tick()
        self.api.send_notification_response.assert_called_once()
        self.assertIn("интерфейс 87 — не замечен", self.show().lower())
        self.assertEqual(self.a.hints[NOTICE], "запрос принят движком")
        self.ui(IDS.NOTIFICATION, c=1)
        self.assertEqual(self.a.hints[NOTICE], "закрытие подтверждено")
        self.ui(IDS.SHOP_FOOD, items=[{}])
        self.assertIn("строк в списке — 1", self.show())

    def test_dialog(self):
        dialog = dict(dialog_id=3, dialog_style=0, dialog_title="Еда и голод", dialog_button1="Хорошо",
                      dialog_info="Инвентарь и голод", dialog_button2="")
        self.api.GetDialog.return_value = dialog
        self.a.dialog(3, 0, dialog["dialog_title"])
        self.tick()
        self.api.SendDialogResponse.assert_called_once()
        self.assertEqual(self.a.hints[DIALOG], "запрос принят движком")
        self.ui(IDS.DIALOG_MENU, c=1)
        self.assertEqual(self.a.hints[DIALOG], "закрытие подтверждено")
        self.a.dialog(5, 2, "Киоск")
        self.assertIn("открыт список в диалоге", self.show())

    def test_unmatched_or_replaced(self):
        self.ui(IDS.NOTIFICATION, o=1, i="Еда и голод", k="???")
        self.assertIn("кнопка не распознана", self.show())
        self.ui(IDS.NOTIFICATION, o=1, i="Совсем другое")
        self.ui(IDS.NOTIFICATION, c=1)
        self.assertEqual(self.a.hints[NOTICE], "окно сменилось")
        self.ui(GI, c=1)
        self.assertNotIn(GUIDE, self.a.hints)

    def test_rejected(self):
        self.ui(GI, o=1, id=FOOD_GUIDE_ID)
        self.api.session.send_json.return_value = False
        self.tick()
        self.assertEqual(self.a.hints[GUIDE], "ошибка запроса закрытия")
        self.assertFalse(self.run.guide_close_sent)

    def test_synchronous_close(self):
        self.ui(GI, o=1, id=FOOD_GUIDE_ID)
        self.api.session.send_json.side_effect = lambda ui, data, **kw: self.ui(ui, **data)
        self.tick()
        self.assertEqual(self.a.hints[GUIDE], "закрытие подтверждено")

    def test_no_false_menu(self):
        self.a.packet(IDS.SHOP_FOOD, IDS)
        self.assertIn("открытие не подтверждено", self.show())
        self.ui(IDS.SHOP_FOOD, c=1)
        self.assertFalse(self.a.menu)

    def test_limits_and_time(self):
        self.a.rpc(3, 2, True)
        self.a.rpc(3, 2, True)
        self.assertEqual(self.a.snapshot()["rpc"], [[3, 2, True, 2]])
        for i in range(1000):
            self.a.rpc(i, 1, False)
            self.a.packet(i, IDS)
        self.now = 13
        self.a.rpc(1234, 123, True)
        snap = self.a.snapshot()
        self.assertEqual(len(snap["rpc"]), 12)
        self.assertEqual(snap["other"], 989)
        self.assertEqual(len(snap["ui"]), 16)
        self.assertFalse(snap["window"])
        self.a.begin("Управление", "pickup", 1)
        self.assertFalse(self.a.snapshot()["rpc"])
        self.assertEqual(self.a.attempt, 2)
        self.a.dialog(1, 0, "secret-probe")
        self.assertNotIn("secret-probe", self.show())
        self.assertLess(len(self.show()), 3000)

    def test_archive_and_reset(self):
        self.ui(IDS.SHOP_FOOD, o=1, items=[{}])
        self.a.quest(False)
        self.a.begin("Дядя Слава", "interact", 1)
        self.assertFalse(self.a.kiosk)
        self.assertIn("строк в списке", format_analysis({"previous_kiosk": self.a.previous()}, True))
        self.a.reconnect()
        self.assertIsNone(self.a.previous())
        self.assertFalse(self.a.events)

    def test_telegram_screen(self):
        # Run the real menu and callback against a stub Telegram context.
        tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
        want = {"show_control", "bots", "selected_bot", "control_keyboard", "read_status"}
        tree.body = [n for n in tree.body if getattr(n, "name", None) in want]
        screen = AsyncMock()
        env = dict(keyboard=lambda rows: rows, show_long_screen=screen, json=json, re=re,
                   format_analysis=format_analysis)
        exec(compile(tree, "main.py", "exec"), env)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "status.json"
            path.write_text(json.dumps(dict(rpc_analysis=self.a.snapshot())))
            ctx = NS(bot_data=dict(batch="x", bots={1:dict(status=path, nick="test")}), user_data={})
            self.assertIn("b:x:1:analysis", str(env["control_keyboard"]("x:1")))
            asyncio.run(env["show_control"](None, ctx, "1", "analysis"))
            self.assertIn("Входящие RPC", screen.await_args.args[2])
            self.assertIn("b:x:1:control", str(screen.await_args.args[3]))


class WorkerTests(unittest.TestCase):
    def test_worker_no_network(self):
        import rakbot
        callbacks = {}
        def register(name, **kw):
            def bind(func):
                callbacks[func.__name__] = func
                return func
            return bind

        # Stop construction before the network loop. Use the real callbacks and status writer.
        class OfflineStop(BaseException):
            pass

        class Offline:
            def __init__(self, *args, **kwargs):
                worker = inspect.currentframe().f_back.f_locals
                api = Mock()
                callbacks["on_quest"](api, KIOSK_TASK)
                worker["send_interaction"](api, 1, "Ларёк")
                callbacks["on_unknown_rpc"](api, 4, b"secret-probe")
                callbacks["on_unknown_rpc"](api, 3, b"ok")
                for ui in (IDS.AUTH, IDS.PASSWORD, IDS.SPAWN_SELECT, IDS.SHOP_FOOD):
                    callbacks["on_interface_packet"](api, 0, ui.to_bytes(2, "little"))
                callbacks["on_ui"](api, IDS.SHOP_FOOD, dict(o=1, items=[{}]))
                worker["report"]("authenticated")
                raise OfflineStop()

        modules = {"bot": NS(Bot=Offline), "core":NS(logger=Mock()), "logic.json_ui":NS(JsonUIConfig=Mock()),
                   "logic.registration":NS(RegistrationConfig=Mock()), "logic.events":NS(emitter=NS(on=register)),
                   "samp.interfaces":NS(InterfaceID=IDS, build_json_packet=Mock()),
                   "samp.packets":NS(PacketBuilder=Mock()), "samp.parsers":NS(RPC_PARSERS={3: True}),
                   "samp.sync":NS(PlayerSyncScheduler=Mock())}
        with tempfile.TemporaryDirectory() as folder, patch.dict(sys.modules, modules), \
                patch.object(rakbot.signal, "signal"), patch.object(sys, "path", list(sys.path)), \
                patch.dict(rakbot.os.environ, {}, clear=True):
            profile = Path(folder) / "account.json"
            profile.write_text(json.dumps(dict(password="example", nick="test", ip="127.0.0.1", port=1)))
            with self.assertRaises(OfflineStop):
                rakbot.worker(profile, "existing", tutorial=True, levelup=True)
            result = json.loads(profile.with_name("status.json").read_text())["rpc_analysis"]
            self.assertEqual(result["rpc"], [[4,12,False,1], [3,2,True,1]])
            self.assertEqual(result["ui"], [[IDS.SHOP_FOOD,1]])
            self.assertIn("строк в списке", result["summary"])
            self.assertNotIn("secret-probe", str(result))


if __name__ == "__main__":
    unittest.main()
