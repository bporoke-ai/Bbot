import unittest
from unittest.mock import Mock
from story_live import engine_notification, execute_engine


class EngineStartTests(unittest.TestCase):
    def setUp(self):
        self.task = 'Завести двигатель'
        self.prompt = {'o': 1, 't': 7, 'h': 'Двигатель', 's': 'Хотите завести двигатель?', 'b': 'Да'}

    def test_actual_quest_text(self):
        action = engine_notification('Заведите двигатель автомобиля', self.prompt)
        self.assertIsNotNone(action)
        self.assertEqual(action.value, 7)

    def test_ordinary_engine_warning(self):
        data = {'o': 1, 't': 7, 's': 12, 'b': 1,
                'i': 'Двигатель автомобиля выключен', 'k': 'Продолжить'}
        action = engine_notification('Заведите двигатель автомобиля', data, 'ordinary')
        self.assertIsNotNone(action)
        api = Mock()
        api.is_connected.return_value = True
        api.getbotsyncstate.return_value = 'vehicle'
        self.assertTrue(execute_engine(api, action))
        api.send_notification_response.assert_called_once_with(c=13, notification_type=7, notification_s=12, button=1)
        self.assertIsNone(engine_notification(self.task, dict(data, b=None), 'ordinary'))
        self.assertIsNone(engine_notification(self.task, dict(data, i='Выключить двигатель?'), 'ordinary'))
        self.assertIsNone(engine_notification(self.task, dict(data, k='Нет'), 'ordinary'))

    def test_explicit_prompt(self):
        a = engine_notification(self.task, self.prompt)
        self.assertEqual((a.kind, a.value), ('engine_start', 7))
        self.assertIsNotNone(engine_notification(self.task, dict(self.prompt, b='→')))

    def test_reject_unrelated(self):
        self.assertIsNone(engine_notification('Купить аптечку', self.prompt))
        for prompt in (dict(self.prompt, s='Заглушить двигатель?'), dict(self.prompt, b='Нет'),
                       dict(self.prompt, t=None), dict(self.prompt, o=0), dict(self.prompt, s='Двигатель уже работает')):
            self.assertIsNone(engine_notification(self.task, prompt))

    def test_dispatch_only_in_vehicle(self):
        a = engine_notification(self.task, self.prompt)
        api = Mock()
        api.is_connected.return_value = True
        api.getbotsyncstate.return_value = 'onfoot'
        self.assertFalse(execute_engine(api, a))
        api.send_call_notification_response.assert_not_called()
        api.getbotsyncstate.return_value = 'vehicle'
        self.assertTrue(execute_engine(api, a))
        api.send_call_notification_response.assert_called_once_with(notification_type=7, button=1)





class EngineCommandTests(unittest.TestCase):
    def test_exact_task_driver_only(self):
        from story_live import execute_engine_command
        api = Mock()
        api.is_connected.return_value = True
        api.getbotsyncstate.return_value = 'vehicle'
        self.assertTrue(execute_engine_command(api, 'Заведите двигатель автомобиля'))
        api.sendchat.assert_called_once_with('/e')

    def test_not_other_tasks_or_on_foot(self):
        from story_live import execute_engine_command
        api = Mock()
        api.is_connected.return_value = True
        api.getbotsyncstate.return_value = 'vehicle'
        for task in ('Сесть в “ласточку” дяди Славы', 'Отправиться в магазин 24/7', 'Купить аптечку'):
            self.assertFalse(execute_engine_command(api, task))
        api.getbotsyncstate.return_value = 'onfoot'
        self.assertFalse(execute_engine_command(api, 'Заведите двигатель автомобиля'))
        api.sendchat.assert_not_called()


if __name__ == '__main__':
    unittest.main()
