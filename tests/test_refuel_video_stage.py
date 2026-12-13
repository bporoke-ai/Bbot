import unittest
from story_guard import StoryGuard, MILESTONES
from story_actions import StoryActions

class FakeAPI:
    def __init__(self): self.calls = []
    def pay_story_fuel(self, grade, liters, total):
        self.calls.append((grade, liters, total))
        return True

class RefuelVideoStageTests(unittest.TestCase):
    def approach_fuel(self):
        guard = StoryGuard()
        for stage in MILESTONES:
            guard.observe(stage["task"])
            if stage["id"] == "drive_fuel": break
        return guard

    def test_exact_video_order(self):
        g = self.approach_fuel()
        g.observe("Заправить автомобиль")
        self.assertTrue(g.allowed)
        self.assertEqual(g.snapshot()["stage_id"], "refuel")
        g.observe("Отъехать от заправки")
        self.assertTrue(g.allowed)
        self.assertEqual(g.snapshot()["stage_id"], "leave_fuel")

    def test_cannot_skip_refuel_stage(self):
        g = self.approach_fuel()
        g.observe("Отъехать от заправки")
        self.assertFalse(g.allowed)

    def test_only_refuel_stage_can_send_payment(self):
        api = FakeAPI()
        actions = StoryActions()
        quote = {"currency":"RUB_GAME", "recommended":"АИ-95",
                 "liters":112, "unit_price":25, "total":2800}
        for stage in ["drive_fuel", "leave_fuel"]:
            actions.tick_fuel(api, stage, quote, True)
        self.assertFalse(api.calls)
        actions.tick_fuel(api, "refuel", quote, True)
        actions.tick_fuel(api, "refuel", quote, True)
        self.assertEqual(api.calls, [("АИ-95",112,2800)])
