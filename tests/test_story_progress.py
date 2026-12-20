import unittest

from story_progress import StoryProgress


FOREMAN = "Прораб - Кириллыч"
GIFT = "Нажми [Получить], чтобы открыть свой подарок"
NOTICE = "Награды получены в «Добычу»"
CALL = {"o": 1, "h": "Дядя Слава", "b": "Ответить", "t": 7,
        "s": "Нажмите 'Ответить' для ответа на звонок дяди Славы."}


class StoryProgressTests(unittest.TestCase):
    def setUp(self):
        self.p = StoryProgress()

    def test_tour_survives_hidden_hud_until_next_task(self):
        self.p.quest("Войти в шахту")
        self.p.hide(2)
        for i, (line, label) in enumerate((
            ("Ну здарова! Крепыши нам нужны, давай я тебе устрою экскурсию?", "Да"),
            ("Во-первых, тебе нужно переодеться. Тут у нас есть раздевалка.", "Далее"),
            ("Здесь тебе и предстоит попотеть.", "Далее"),
            ("После того как выкопал руду, её нужно отнести на ленту сдачи.", "Далее"),
            ("Ладно... Думаю я тебе все доходчиво объяснил, а там разберешься.", "За работу!"),
        )):
            npc = FOREMAN, line, [{"key": i, "text": label}]
            self.assertEqual(self.p.npc_key(npc, i + 5), i)
            self.p.replies.add(npc[:2])
            self.assertIsNone(self.p.npc_key(npc, i + 6))
        self.p.quest("Переодеться в рабочую форму")
        self.assertIsNone(self.p.npc_key(npc, 15))

    def test_quit_only_at_matching_step_with_distinct_keys(self):
        npc = (FOREMAN, "Уже хочешь <font color='#ff0000'>уволиться</font>? Быстро однако...",
               [{"key": 5, "text": "Остаться"}, {"key": 3, "text": "Уволиться"}])
        self.assertIsNone(self.p.npc_key(npc, 0))
        self.p.quest("Уволиться с работы и сдать форму")
        self.assertEqual(self.p.npc_key(npc, 1), 3)
        self.assertIsNone(self.p.npc_key(("Другой", *npc[1:]), 1))
        self.assertIsNone(self.p.npc_key((FOREMAN, "Перевод?", npc[2]), 1))
        for key in (False, None, -1, 5):
            npc[2][1]["key"] = key
            self.assertIsNone(self.p.npc_key(npc, 2))

    def test_farewell_expires_and_repeated_hide_cannot_extend_it(self):
        npc = "Дядя Слава | Обучение", "Приезжай", [{"key": 2, "text": "Хорошо"}]
        self.p.quest("Вернуться к дяде Славе")
        self.p.hide(0)
        self.assertEqual(self.p.npc_key(npc, 6), 2)
        self.p.hide(25)
        self.assertIsNone(self.p.npc_key(npc, 31))

    def test_one_call_per_task(self):
        for task in ("Отъехать от заправки", "Сесть в автомобиль", "Отправиться в Арзамас",
                     "Выйти из шахты", "Сесть в автомобиль"):
            self.p.quest(task)
            self.p.hide(1)
            self.p.observe_call(CALL, 16)
            self.assertEqual(self.p.take_call(17), 7)
            self.p.quest(task)
            self.p.observe_call(CALL, 18)
            self.assertIsNone(self.p.take_call(19))

    def test_expired_unexpected_cancelled_or_stale_call(self):
        self.p.quest("Сесть в автомобиль")
        for fields in ({"t": True}, {"s": "Подтвердите"}, {"h": "Другой"}, {"b": "Купить"}):
            self.p.observe_call(CALL, 0)
            self.p.observe_call(dict(CALL, **fields), 1)
            self.assertIsNone(self.p.take_call(1))
        self.p.observe_call(CALL, 2)
        self.assertIsNone(self.p.take_call(13))
        self.p.observe_call(CALL, 14)
        self.p.observe_call({"c": 1}, 15)
        self.assertIsNone(self.p.take_call(16))
        self.p.observe_call(CALL, 17)
        self.p.quest("Другое")
        self.assertIsNone(self.p.take_call(18))

    def test_evidence_requires_a_fresh_nonempty_ordered_chain(self):
        self.p.case_menu([1])
        self.p.case_result([2])
        self.p.notification(NOTICE)
        self.assertEqual(self.p.snapshot(), {})
        self.p.quest(GIFT)
        self.p.case_menu([])
        self.p.case_result([2])
        self.p.notification(NOTICE)
        self.assertEqual(self.p.snapshot(), {"stage": "prompt"})
        self.p.case_menu([1])
        self.p.case_result([])
        self.p.notification(NOTICE)
        self.assertEqual(self.p.snapshot(), {"stage": "menu"})
        self.p.case_result([2])
        self.p.notification("Вы получили 496 рублей")
        self.assertEqual(self.p.snapshot(), {"stage": "preview"})
        self.p.quest("Другое")
        self.p.notification(NOTICE)
        self.assertEqual(self.p.snapshot(), {})

    def test_gift_notices_are_not_a_balance_or_a_sum(self):
        self.p.quest(GIFT)
        self.p.hide(1)
        for _ in range(2):
            self.p.quest(GIFT)
            self.p.case_menu([1])
            self.p.case_result([2])
            self.p.notification(NOTICE)
            self.p.notification("Вы получили 123 рублей")
            self.p.notification("{FFFFFF}Получен {85D359}3 {FFFFFF}уровень!")
            self.p.notification("{ffffff}Получено {f7c626}18 {ffffff}ед. опыта")
        self.assertEqual(self.p.snapshot(), {"stage": "notified", "rubles": 123, "level": 3, "xp": 18})
