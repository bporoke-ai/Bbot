import ast
import re
import unittest
from pathlib import Path
from levelup import LevelUpWalker
from tutorial import slava_map_target, slava_interaction_ready

class FakeAPI:
    def __init__(self):
        self.actions = []
    def select_spawn(self, value):
        self.actions.append(("spawn", value))
        return True
    def getbotposition(self):
        return (0, 0, 0)
    def MoveToCoord(self, *args, **kwargs):
        self.actions.append(("move", args))
    def StopMoveToCoord(self):
        self.actions.append(("stop",))

class StoryTests(unittest.TestCase):
    def test_choice(self):
        # No Telegram dependency for this pure parser.
        tree = ast.parse((Path(__file__).resolve().parents[1] / "main.py").read_text())
        fn = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                  and node.name == "parse_levelup_accounts")
        ns = {"re": re}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "main.py", "exec"), ns)
        parse = ns["parse_levelup_accounts"]
        self.assertEqual(parse("Ivan_Petrov - | сюжет\nAnton_Ivanov abc def | без сюжета", 10),
                         ([("Ivan_Petrov", None, True), ("Anton_Ivanov", "abc def", False)], None))
        self.assertTrue(parse("Ivan_Petrov -", 10, True)[0][0][2])
        self.assertIsNone(parse("Ivan_Petrov -\nIvan_Petrov -", 10)[0])

    def test_story_spawn_without_walking(self):
        now = [0.]
        api = FakeAPI()
        walker = LevelUpWalker(clock=lambda: now[0])
        walker.tick(api, False, False, [3], allow_walk=False)
        now[0] = 100
        walker.tick(api, True, True, [], allow_walk=False)
        self.assertEqual(api.actions, [("spawn", 3)])
        self.assertIsNone(walker.next_walk)

    def test_normal_walker(self):
        now = [0.]
        api = FakeAPI()
        walker = LevelUpWalker(clock=lambda: now[0])
        walker.tick(api, True, True)
        now[0] = 16
        walker.tick(api, True, True)
        self.assertEqual(api.actions[-1][0], "move")

    def test_local_npc_at_different_spawns(self):
        icons = {1: {"type": 85, "style": 0, "position": (5, 0, 0)},
                 2: {"type": 85, "style": 0, "position": (200, 0, 0)}}
        labels = [{"text": "Дядя Слава Подойдите для взаимодействия",
                   "position": icon["position"]} for icon in icons.values()]
        task = "Подойти к Дяде Славе"
        self.assertEqual(slava_map_target(task, icons, labels, (0, 0, 0), "onfoot", False), (5, 0, 0))
        self.assertEqual(slava_map_target(task, icons, labels, (195, 0, 0), "onfoot", False), (200, 0, 0))
        self.assertIsNone(slava_map_target(task, icons, labels, (100, 0, 0), "onfoot", False))
        self.assertTrue(slava_interaction_ready("Вернуться к Дяде Славе", icons, labels, (5, 0, 0)))

if __name__ == "__main__":
    unittest.main()
