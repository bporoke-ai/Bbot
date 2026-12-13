import unittest
from story_guard import MILESTONES, StoryGuard, skip_label

class StoryGuardTests(unittest.TestCase):
    def test_midpoint_cannot_start(self):
        guard = StoryGuard()
        guard.observe(MILESTONES[18]["task"])
        self.assertFalse(guard.allowed)
        self.assertEqual(guard.index, -1)

    def test_complete_order_is_not_live_completion(self):
        guard = StoryGuard()
        for stage in MILESTONES:
            guard.observe(stage["task"])
            self.assertTrue(guard.allowed)
            guard.observe(stage["task"])
        self.assertEqual(guard.index, len(MILESTONES)-1)
        self.assertFalse(guard.snapshot()["completed"])

    def test_skip_blocks_until_new_run(self):
        guard = StoryGuard()
        guard.observe(MILESTONES[0]["task"])
        guard.observe(MILESTONES[5]["task"])
        self.assertFalse(guard.allowed)
        guard.observe(MILESTONES[1]["task"])
        self.assertFalse(guard.allowed)

    def test_unknown_pauses_without_advancing(self):
        guard = StoryGuard()
        guard.observe(MILESTONES[0]["task"])
        guard.observe("Неизвестный этап")
        self.assertFalse(guard.allowed)
        self.assertEqual(guard.index, 0)
        guard.observe(MILESTONES[1]["task"])
        self.assertTrue(guard.allowed)

    def test_skip_labels(self):
        for text in ("Пропуск поездки", "Сократить поездку", "Прекратить обучение?", "/stopq"):
            self.assertTrue(skip_label(text))
        self.assertFalse(skip_label("Хорошо"))
