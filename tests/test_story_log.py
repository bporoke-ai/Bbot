import ast
import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace
from story_log import story_infos, format_story_log

class StoryLogTests(unittest.TestCase):
    def setUp(self):
        self.info = {"nick": "Ivan_Petrov", "story": True, "online": True}
        self.details = {"tutorial_task": "Добыть руду", "story_progress": {"stage": 21, "total": 28},
                        "story_action_status": "Раскопка руды: 84%", "tutorial_trace": ["Диалог", "Начало добычи"]}
        self.shared = {"batch": "deadbeef", "levelup": {"batch": "deadbeef",
                       "infos": {1: self.info, 2: {"story": False}}}, "bots": {}}

    def test_only_current_story(self):
        self.assertEqual(list(story_infos(self.shared)), [1])
        self.shared["batch"] = "cafebabe"
        self.assertEqual(story_infos(self.shared), {})

    def test_kiosk_worker_version(self):
        details = {"story_progress": {"stage_id": "kiosk"}}
        self.assertIn("не совпадает", format_story_log(1, self.info, details, True))
        details["kiosk_version"] = 4
        self.assertIn("Киоск v4 · игровой процесс", format_story_log(1, self.info, details, True))

    def test_live_snapshot(self):
        log = format_story_log(1, self.info, self.details, True)
        for expected in ("Ivan_Petrov", "Добыть руду", "21/28", "84%", "Начало добычи"):
            self.assertIn(expected, log)

    def test_medkit_result_survives_change_of_objective_without_duplication(self):
        result = "Аптечка · слот 4 · HP 50 → 100"
        for action in (result, "24/7 · вышел из интерьера"):
            details = dict(self.details, story_medkit=result, story_action_status=action)
            log = format_story_log(1, self.info, details, True)
            self.assertEqual(log.count(result), 1)
            self.assertIn(action, log)

    def test_waiting_and_stopped(self):
        self.assertIn("ещё не получено", format_story_log(1, {"event": "ожидает запуска"}, {}, False))
        self.info["stop"] = True
        log = format_story_log(1, self.info, self.details, False)
        self.assertIn("Остановлен", log)
        self.assertIn("Последнее задание", log)

    def test_blocked(self):
        self.details["story_progress"]["blocked"] = "Нарушена последовательность"
        log = format_story_log(1, self.info, self.details, True)
        self.assertIn("Заблокирован", log)
        self.assertIn("Нарушена последовательность", log)

    def test_group_message_size(self):
        info = {"nick": "x"*200, "fatal": True, "event": "x"*500}
        details = {"tutorial_task": "x"*500, "story_progress": {"stage": 28, "total": 28},
                   "story_action_status": "x"*500}
        body = "\n\n".join(format_story_log(n, info, details, False, True) for n in range(1, 11))
        self.assertLess(len(body) + 100, 4096)

    def test_button_only_for_story(self):
        tree = ast.parse((Path(__file__).resolve().parents[1] / "main.py").read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "bot_keyboard")
        ns = {"keyboard": lambda rows: rows}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "main.py", "exec"), ns)
        ctx = SimpleNamespace(bot_data=self.shared)
        entry = {"levelup": True, "levelup_info": self.info,
                 "process": SimpleNamespace(poll=lambda: 0)}
        rows = ns["bot_keyboard"](ctx, 1, entry)
        self.assertIn(("📋 ЛОГ", "b:deadbeef:1:storylog"), [b for row in rows for b in row])
        self.info["story"] = False
        rows = ns["bot_keyboard"](ctx, 1, entry)
        self.assertFalse(any(b[0] == "📋 ЛОГ" for row in rows for b in row))

    def test_group_open_and_refresh(self):
        tree = ast.parse((Path(__file__).resolve().parents[1] / "main.py").read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "show_story_group_log")
        sent, edited = [], []
        async def send(text, **kwargs): sent.append((text, kwargs))
        async def edit(update, text, **kwargs): edited.append((text, kwargs))
        import time
        ns = dict(story_infos=story_infos, format_story_log=format_story_log, time=time,
                  keyboard=lambda rows: rows, show_screen=edit)
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "main.py", "exec"), ns)
        show = ns["show_story_group_log"]
        update = SimpleNamespace(effective_chat=SimpleNamespace(send_message=send))
        ctx = SimpleNamespace(bot_data=self.shared)
        asyncio.run(show(update, ctx, "deadbeef"))
        self.assertEqual(len(sent), 1)
        self.assertIn("Ivan_Petrov", sent[0][0])
        self.assertIn("\n\n#1", sent[0][0])
        asyncio.run(show(update, ctx, "deadbeef", refresh=True))
        self.assertEqual(len(edited), 1)
        asyncio.run(show(update, ctx, "cafebabe"))
        self.assertIn("устарела", sent[-1][0])

if __name__ == "__main__":
    unittest.main()
