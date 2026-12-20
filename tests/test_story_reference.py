import unittest
from story_reference import STAGES, reference_matches


class StoryReferenceTests(unittest.TestCase):
    def test_exact_task_and_formatting(self):
        self.assertEqual(reference_matches("{FF0000} ПОДОЙТИ К ДЯДЕ СЛАВЕ "),
                         [{"at_seconds": 0, "description": "Подойти к Дяде Славе"}])

    def test_repeated_task_is_not_guessed(self):
        self.assertEqual([x["at_seconds"] for x in reference_matches("Вернуться к Дяде Славе")], [20, 590])
        self.assertEqual([x["at_seconds"] for x in reference_matches("Сесть в автомобиль")], [150, 560])

    def test_quote_variants(self):
        self.assertEqual(reference_matches('Выйти из магазина «24/7»'),
                         reference_matches('Выйти из магазина 24/7'))
        self.assertEqual(len(reference_matches('Выйти из магазина 24/7')), 2)

    def test_unknown_is_not_matched(self):
        for task in (None, '', 'Подойти к другому NPC', 'Дядя Слава', 'Отменить обучение'):
            self.assertEqual(reference_matches(task), [])

    def test_reference_times_ordered(self):
        times = [s[0] for s in STAGES]
        self.assertEqual(times, sorted(set(times)))
        self.assertLessEqual(max(times), 761)
