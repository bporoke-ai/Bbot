"""Offline CBT-2 group tests. No Telegram, game server, or real profiles."""
import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

import cbt_group as group
import rakbot

ROOT = Path(__file__).resolve().parents[1]


def load_handlers():
    spec = importlib.util.spec_from_file_location("offline_main", ROOT / "main.py")
    module = importlib.util.module_from_spec(spec)
    stubs = {"telegram": NS(Update=object, InlineKeyboardButton=lambda t, callback_data: (t, callback_data),
                            InlineKeyboardMarkup=lambda rows: rows),
             "telegram.error": NS(BadRequest=ValueError, TelegramError=RuntimeError),
             "telegram.ext": NS(Application=Mock(), CallbackQueryHandler=Mock(), CommandHandler=Mock(),
                                ContextTypes=NS(DEFAULT_TYPE=object), MessageHandler=Mock(), filters=Mock())}
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module


class GroupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.m = load_handlers()
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.m.show_screen = AsyncMock()
        self.shared = dict(batch="abc12345", cbt_group="abc12345", bots={}, stop_launch=False, reg=None)
        self.ctx = NS(user_data={}, bot_data=self.shared, args=[])
        self.update = NS(effective_user=NS(id=1), effective_chat=NS(type="private", send_message=AsyncMock()),
                         callback_query=NS(data="", answer=AsyncMock()))

    def entry(self, nick):
        path = self.root / nick / "status.json"
        path.parent.mkdir()
        path.write_text(json.dumps(dict(state="authenticated", in_world=True,
                                        character=dict(position=[1, 2, 3], sync="onfoot"))))
        process = Mock()
        process.poll.return_value = None
        return dict(nick=nick, status=path, process=process, cbt_group=True)

    def test_profile_selection(self):
        with patch.object(rakbot, "DATA", self.root):
            nick = "Alex_Test"
            path = rakbot.get_profile(group.HOST, group.PORT, nick, "example")
            saved = path.read_bytes()
            self.assertEqual(group.accounts(nick, 4, rakbot.saved_cbt_profile), [(nick, None)])
            self.assertEqual(path.read_bytes(), saved)
            for raw in ("No_Profile", "../Invalid", "Alex_Test alex_test", "Alex_Test example", ""):
                with self.assertRaises(ValueError):
                    group.accounts(raw, 4, rakbot.saved_cbt_profile)
            path.unlink()
            with self.assertRaises(ValueError):
                rakbot.launch(group.HOST, group.PORT, nick, "existing", cbt2=True)
            self.assertFalse(path.exists())

    def test_cap_and_destinations(self):
        for limit in (1, 4, 100):
            with self.assertRaises(ValueError):
                group.accounts("A_B C_D E_F G_H I_J", limit, lambda n: True)
        with self.assertRaises(ValueError):
            group.accounts("A_B C_D", 1, lambda n: True)
        self.assertEqual(group.destinations("5 6 -7", [1, 3]), {1: [5, 6, -7], 3: [5, 6, -7]})
        for raw in ("1 nan 3", "0 1 2 3", "4 1 2 3", "1 2 3 4\n1 5 6 7", "1 2", "inf 2 3", "1 2 3\n2 3 4"):
            with self.assertRaises(ValueError):
                group.destinations(raw, [1, 2])

    async def test_menu_and_private_access(self):
        m, ctx, u = self.m, self.ctx, self.update
        with patch.object(m, "allowed", return_value=True):
            u.callback_query.data = "mode:cbt2"
            await m.button_callback(u, ctx)
            self.assertIn("cbt:group", str(m.show_screen.await_args))
            u.callback_query.data = "cbt:register"
            await m.button_callback(u, ctx)
            self.assertTrue(ctx.user_data["register"])
            u.callback_query.data = "cbt:group"
            await m.button_callback(u, ctx)
            self.assertEqual(ctx.user_data, {"step":"cbt_accounts"})
            u.effective_chat.type = "group"
            u.callback_query.data = "cbt:register"
            await m.button_callback(u, ctx)
            self.assertEqual(ctx.user_data, {"step":"cbt_accounts"})

    async def test_saved_group_flow(self):
        m = self.m
        m.run_batch = AsyncMock()
        self.ctx.user_data.update(step="cbt_accounts")
        with patch.object(rakbot, "saved_cbt_profile", return_value=True), patch.object(m, "max_bots", return_value=4):
            await m.cbt_group_input(self.update, self.ctx, "Alex_Test\nIvan_Test")
            await self.shared["launch_task"]
        self.assertIsNone(self.shared["reg"])
        self.assertTrue(group.active(self.shared, self.shared["batch"]))
        args = m.run_batch.await_args.args
        self.assertEqual(args[1:5], ([("Alex_Test",None),("Ivan_Test",None)],group.HOST,group.PORT,"existing"))
        self.assertEqual(args[6:], (None,False,True))

    async def test_staggered_start_keeps_both_sessions_and_respects_ram(self):
        m = self.m
        clock = [0]
        starts = []
        async def wait(delay):
            clock[0] += delay
        async def launch(fn, *args):
            self.assertEqual(args[3:], ("existing",None,None,False,False,False,True))
            starts.append(clock[0])
            entry = self.entry(args[2])
            return entry["process"], entry["status"]
        m.asyncio = NS(sleep=wait, to_thread=launch, get_running_loop=lambda: NS(time=lambda: clock[0]))
        m.resource_snapshot = Mock(side_effect=[None, None, (0,)])
        m.record_registration = AsyncMock()
        progress = NS(text="", edit_text=AsyncMock())
        accounts = [(name,None) for name in ("Alex_Test","Ivan_Test","Max_Test")]
        await m.run_batch(self.shared, accounts, group.HOST, group.PORT, "existing", progress, cbt2=True)
        self.assertEqual(starts,[0,10])
        self.assertIn("RAM", progress.edit_text.await_args.args[0])
        self.assertTrue(all(e["process"].poll() is None for e in self.shared["bots"].values()))
        m.record_registration.assert_not_awaited()
        self.assertFalse(accounts)

    def test_group_report_distinguishes_login_and_spawn(self):
        entries = self.shared["bots"]
        entries.update({i:self.entry(str(i)) for i in range(1, 4)})
        entries[1]["status"].write_text('{"state":"authenticated","in_world":false}')
        entries[2]["status"].write_text('{"state":"submitted","in_world":false}')
        self.shared.update(batch_total=4, cbt_registry_count=7, cbt_errors={4:"ошибка"})
        report = group.summary(self.shared, self.m.read_status)
        for part in ("Запущено процессов · 3/4", "Вход подтверждён · 2/4", "В игре · 1/4",
                     "Ошибок входа · 1", "#4 · ошибка", "accounts.json до запуска · 7"):
            self.assertIn(part, report)
        self.assertFalse(group.login_confirmed({"state":"authenticated", "server_queue":True}))
        self.assertTrue(group.login_confirmed({"state":"submitted", "in_world":True}))

    async def test_server_queue_has_a_deadline(self):
        m = self.m
        entry = self.entry("Test_Wait")
        entry["status"].write_text('{"state":"submitted", "server_queue":true}')
        clock = [0]
        async def sleep(delay):
            clock[0] += delay
            if clock[0] > 121:
                raise AssertionError("deadline exceeded")
        async def launch(*args):
            return entry["process"], entry["status"]
        async def stop(item):
            item["process"].poll.return_value = 1
        m.stop_process = AsyncMock(side_effect=stop)
        m.asyncio = NS(sleep=sleep, to_thread=launch, get_running_loop=lambda: NS(time=lambda: clock[0]))
        m.resource_snapshot = Mock(return_value=None)
        progress = NS(text="", edit_text=AsyncMock())
        await m.run_batch(self.shared, [("Test_Wait",None)], group.HOST, group.PORT,
                          "existing", progress, cbt2=True)
        self.assertEqual(clock[0],120)
        m.stop_process.assert_awaited_once()
        final = progress.edit_text.await_args.args[0]
        self.assertIn("вход не подтверждён за 120 с", final)
        self.assertIn("В игре · 0/1", final)

    async def test_launch_failure_does_not_print_sensitive_values(self):
        m = self.m
        m.resource_snapshot = Mock(return_value=None)
        progress = NS(text="", edit_text=AsyncMock())
        with patch.object(rakbot,"launch",side_effect=RuntimeError("sensitive-value")), self.assertLogs(level="ERROR") as logs:
            await m.run_batch(self.shared, [("Test_Launch",None)], group.HOST, group.PORT,
                              "existing", progress, cbt2=True)
        final = progress.edit_text.await_args.args[0]
        self.assertIn("#1 · не удалось запустить процесс", final)
        self.assertNotIn("sensitive-value", final + str(logs.output))

    async def test_assign_stop_and_stale_buttons(self):
        m, ctx, u = self.m, self.ctx, self.update
        entries = self.shared["bots"]
        entries.update({1:self.entry("A_B"), 2:self.entry("C_D")})
        paths = [e["status"].with_name("control_request.json") for e in entries.values()]
        batch = self.shared["batch"]
        await m.cbt_group_action(u, ctx, batch, "walk")
        await m.cbt_group_input(u, ctx, "1 1 2 3\n2 4 5 6")
        self.assertEqual([json.loads(p.read_text())["value"] for p in paths], [[1,2,3],[4,5,6]])
        await m.cbt_group_tasks(u, ctx, batch, {1:[7,8,9]})
        self.assertEqual(json.loads(paths[0].read_text())["value"], [1,2,3])
        await m.cbt_group_action(u, ctx, "11111111", "halt")
        self.assertTrue(all(json.loads(p.read_text())["action"] == "walk" for p in paths))
        await m.cbt_group_action(u, ctx, batch, "halt")
        self.assertEqual([json.loads(p.read_text())["action"] for p in paths],["halt","halt"])
        with patch.object(m, "allowed", return_value=True):
            await m.cbt_group_action(u, ctx, batch, "stop")
        self.assertTrue(self.shared["stop_launch"])
        for e in entries.values():
            e["process"].terminate.assert_called_once()

    async def test_skips_unready_frozen_and_stopped(self):
        entries = self.shared["bots"]
        entries.update({i:self.entry(str(i)) for i in (1,2,3)})
        entries[1]["status"].write_text('{"state":"authenticated","in_world":false}')
        entries[2]["status"].write_text('{"state":"authenticated","in_world":true,"frozen":true}')
        entries[3]["process"].poll.return_value = 0
        await self.m.cbt_group_tasks(self.update, self.ctx, self.shared["batch"], {i:[1,2,3] for i in entries})
        self.assertFalse(list(self.root.rglob("control_request.json")))

    def test_worker_uses_offered_spawn_and_accepts_tasks_without_story(self):
        callbacks = {}
        def register(event, **kwargs):
            def bind(fn):
                callbacks[fn.__name__] = fn
                return fn
            return bind
        api = Mock()
        api.session.connected = True
        api.session.is_reconnecting.return_value = False
        api.session.registration.status.return_value = {"state": "authenticated"}
        api.getbotposition.return_value = (3, 2, 1)
        api.getbotsyncstate.return_value = "onfoot"
        api.getbottargetposition.return_value = api.GetDialog.return_value = None
        api.getall3dtextlabels.return_value = {}
        for method in ("getbotid","getbotinterior","getbothealth","getbotarmour","getbotmoney","getbotskin"):
            getattr(api,method).return_value = 0
        api.MoveToCoord.return_value = 12
        def connect():
            callbacks["on_spawn_menu"](api, 50, {"m":[False, 7, 9]})
            return True
        def spawn(option):
            callbacks["on_spawn"](api)
            callbacks["on_position"](api, 3, 2, 1)
            return True
        api.connect.side_effect = connect
        api.select_spawn.side_effect = spawn
        class Offline:
            def __init__(self,*args,**kwargs):
                self.api = api
                self.session = api.session
            def close(self):
                pass
        class Done(BaseException):
            pass
        status = self.root / "status.json"
        entry = {"status":status, "process":Mock(), "cbt_group": True}
        entry["process"].poll.return_value = None
        states = []
        def tick(_):
            states.append(json.loads(status.read_text()))
            if len(states) == 1:
                self.m.write_control(entry, "walk", [5,6,7])
            elif len(states) == 2:
                self.m.write_control(entry, "halt")
            else:
                raise Done()
        ids = NS(AUTH=38, PASSWORD=50, SPAWN_SELECT=50, NOTIFICATION=13, DIALOG_MENU=10,
                 NPC_DIALOG=63, DIALOG_NPC=114, SHOP_FOOD=3, CASES=73, INVENTORY=33,
                 CINEMATIC=76, REWARD=74, QUEST_TASK=39, CALL_NOTIFICATION=65)
        modules = {"bot":NS(Bot=Offline), "core":NS(logger=Mock()), "logic.json_ui":NS(JsonUIConfig=Mock()),
                   "logic.registration":NS(RegistrationConfig=Mock()),"logic.events":NS(emitter=NS(on=register)),
                   "samp.interfaces":NS(InterfaceID=ids,build_json_packet=Mock()),
                   "samp.packets":NS(PacketBuilder=Mock()),"samp.parsers":NS(RPC_PARSERS={}),
                   "samp.sync":NS(PlayerSyncScheduler=Mock()), "brversion":Mock()}
        profile = self.root / "account.json"
        profile.write_text(json.dumps(dict(nick="Test_One",ip=group.HOST,port=group.PORT,password="example")))
        with patch.dict(sys.modules, modules), patch.object(rakbot.signal,"signal"), \
                patch.object(sys,"path",list(sys.path)), patch("time.sleep",tick), \
                patch.dict(rakbot.os.environ, {}, clear=True), self.assertRaises(Done):
            rakbot.worker(profile, "existing", cbt2=True)
        self.assertTrue(group.ready(states[0]))
        self.assertIn("Движение запущено", states[1]["control_result"])
        self.assertIn("Движение остановлено", states[2]["control_result"])
        api.select_spawn.assert_called_once_with(7)
        api.MoveToCoord.assert_called_once_with(5,6,7,mode="walk",stop_on_dialog=True)
        api.StopMoveToCoord.assert_called_once()
        api.sendchat.assert_not_called()
