"""Guards at the boundary between the live quest and Bbot controls."""

import unittest
from unittest.mock import Mock

from story_controller import SlavaStory
from tutorial import APPROACH_TASK, KIOSK_TASK, RETURN_TASK, skip_label


class StoryGuardTests(unittest.TestCase):
    def test_levelup_kiosk_resume_requires_existing_character_and_first_live_task(self):
        for existing, previous, allowed in (
            (True, "", True),
            (False, "", False),
            (True, "Неизвестное задание", False),
            (True, RETURN_TASK, False),
            (True, APPROACH_TASK, True),
            (False, APPROACH_TASK, True),
        ):
            with self.subTest(existing=existing, previous=previous):
                story = SlavaStory([], Mock(), levelup=True, existing=existing)
                story.quest(previous)
                story.quest(KIOSK_TASK)
                self.assertIsNone(story.hide(KIOSK_TASK))
                story.quest(" {ffeeaa}Перекусить в уличном киоске ")
                self.assertEqual(story.kiosk_allowed, allowed)
                self.assertEqual(story.started, allowed)
                self.assertEqual(story.path.options, ())

    def test_auto_can_resume_its_kiosk(self):
        story = SlavaStory([], Mock())
        story.quest(KIOSK_TASK)
        self.assertTrue(story.kiosk_allowed)

    def test_kiosk_never_uses_generic_route_or_npc_handlers(self):
        story = SlavaStory([], Mock(), levelup=True, existing=True)
        story.quest(KIOSK_TASK)
        api = Mock()
        for visible in (KIOSK_TASK, None, "", APPROACH_TASK):
            story.tick(
                api,
                visible,
                frozen=False,
                icons={},
                labels=[],
                checkpoint=None,
                race_checkpoint=None,
                npc=("Дядя Слава | Обучение", "Продолжить?", [{"key": 1, "text": "Хорошо"}]),
                npc_keys={1},
                interact=api.pickup_interact,
                watch_json=api.send_json,
            )
        self.assertEqual(api.mock_calls, [])

    def test_per_character_and_manual_control(self):
        left = SlavaStory([], Mock(), levelup=True)
        right = SlavaStory([], Mock(), levelup=True)
        left.quest(APPROACH_TASK)
        left.state = "manual_stage"
        left.quest(APPROACH_TASK)
        self.assertEqual(left.state, "manual_stage")
        left.quest(KIOSK_TASK)
        self.assertTrue(left.kiosk_allowed)
        self.assertFalse(right.kiosk_allowed)
        self.assertIsNot(left.path, right.path)
        self.assertIsNot(left.medkit, right.medkit)
        left.reset()
        self.assertFalse(left.kiosk_allowed)
        self.assertFalse(left.started)

    def test_skip_labels(self):
        for text in ("Пропуск поездки", "Сократить поездку", "Прекратить обучение?", "/stopq"):
            self.assertTrue(skip_label(text))
        self.assertFalse(skip_label("Хорошо"))

    def test_reopening_dialog_with_identical_text_requires_new_response(self):
        story = SlavaStory([], Mock())
        old = dict(dialog_id=19, dialog_title="Рабочий день - Завершен", updated_at=5)
        story.path.answered_dialog = old
        self.assertTrue(story.dialog_clear(dict(old)))
        self.assertFalse(story.dialog_clear(dict(old, updated_at=6)))

    def test_restore_visible_task_only_accepts_new_checkpoints(self):
        story = SlavaStory([], Mock())
        story.medkit.inv_closed = True
        for task in ("Ехать на заправку", "Выйти из шахты"):
            story.quest(task)
            story.checkpoint(task, (1, 2, 3))
            self.assertIsNone(story.hide(task))
            story.quest(task)
            self.assertEqual(story.drive.points, {})
            self.assertIsNone(story.walk.target)
            story.checkpoint(task, (4, 5, 6))
            self.assertTrue(story.drive.points or story.walk.target)
