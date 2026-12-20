import unittest
from unittest.mock import Mock
from story_live import vehicle_hint_update, answered_transport_dialog, close_vehicle_hint


class RentalFlowTests(unittest.TestCase):
    def setUp(self):
        self.task = 'Сесть в “ласточку” дяди Славы'
        self.menu = {'dialog_id': 25, 'dialog_style': 2, 'dialog_title': 'Вызов транспорта',
                     'dialog_button1': 'Выбрать', 'dialog_info': 'Ласточка дяди Славы\tБесплатно',
                     'updated_at': 10.0}

    def test_modal_id(self):
        self.assertEqual(vehicle_hint_update({'o': 1, 'id': 21}), 'open')
        self.assertEqual(vehicle_hint_update({'o': 1, 'id': 23}), 'other')
        self.assertEqual(vehicle_hint_update({'c': 1, 'id': 21}), 'close')
        self.assertIsNone(vehicle_hint_update({'c': 1, 'id': 23}))

    def test_answered_menu(self):
        self.assertTrue(answered_transport_dialog(self.task, self.menu, dict(self.menu)))
        self.assertFalse(answered_transport_dialog(self.task, self.menu, None))
        self.assertFalse(answered_transport_dialog(self.task, self.menu, dict(self.menu, updated_at=11)))
        self.assertFalse(answered_transport_dialog('Подойти к парковке автомобилей', self.menu, self.menu))
        other = dict(self.menu, dialog_title='Другое меню')
        self.assertFalse(answered_transport_dialog(self.task, other, other))

    def test_reliable_close(self):
        session = Mock()
        session.send_json.return_value = True
        self.assertTrue(close_vehicle_hint(session))
        session.send_json.assert_called_once_with(87, {'c': 1}, packet_name='interface_vehicle_hint_close')


if __name__ == '__main__':
    unittest.main()
