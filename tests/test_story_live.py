import unittest
from unittest.mock import Mock
from story_live import Action, vehicle_dialog_action, execute, tutorial_control_delay


class StoryLiveTests(unittest.TestCase):
    def test_fast_tutorial_controller_only(self):
        opts = dict(test_mode=True, authenticated=True, active=True)
        self.assertEqual(tutorial_control_delay(1.0, **opts), 0.25)
        self.assertEqual(tutorial_control_delay(0.15, **opts), 0.15)
        for flag in opts:
            self.assertEqual(tutorial_control_delay(1.0, **dict(opts, **{flag: False})), 1.0)

    def test_vehicle(self):
        d = {'dialog_id': 7, 'dialog_style': 5, 'dialog_title': 'Вызов транспорта', 'dialog_button1': 'Выбрать', 'dialog_info': 'Номер\tНазвание\tСтоимость\n1\tЛасточка дяди Славы\tБесплатно'}
        self.assertEqual(vehicle_dialog_action('Подойти к парковке автомобилей', d), Action('transport', 0))
        self.assertIsNone(vehicle_dialog_action('Войти в шахту', d))
        d['dialog_info'] = d['dialog_info'].replace('Бесплатно', '1000')
        self.assertIsNone(vehicle_dialog_action('Подойти к парковке автомобилей', d))

    def test_dispatch(self):
        api = Mock()
        api.is_connected.return_value = True
        api.SendDialogResponse.return_value = True
        self.assertTrue(execute(api, Action('transport', 0)))
        api.SendDialogResponse.assert_called_once_with(r=1, l=0)

    def test_disconnected(self):
        api = Mock()
        api.is_connected.return_value = False
        self.assertFalse(execute(api, Action('transport', 0)))
        api.SendDialogResponse.assert_not_called()
