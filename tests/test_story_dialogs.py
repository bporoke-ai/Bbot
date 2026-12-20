import unittest
from unittest.mock import Mock
from story_dialogs import choose, execute
from story_live import Action


def dialog(title, info, b1, b2='', style=0):
    return dict(dialog_id=8, dialog_style=style, dialog_title=title,
                dialog_info=info, dialog_button1=b1, dialog_button2=b2)


class Tests(unittest.TestCase):
    def test_shop(self):
        d = dialog('Магазин 24/7', '1. Фейерверки\t50000 руб\n2. Аптечка\t300 руб\n3. Ремонтный набор\t400 руб', 'Купить', style=2)
        self.assertEqual(choose('Купить аптечку', d), Action('shop_medkit', 1))
        self.assertEqual(choose('Купить ремонтный набор', d), Action('shop_repair', 2))
        self.assertIsNone(choose('Войти в шахту', d))

    def test_cached_first_shop_menu_does_not_buy_repair_kit(self):
        old = dialog('Магазин 24/7', '1. Аптечка\n2. Ремонтный набор', 'Купить', style=2)
        old['updated_at'] = 1.0
        task = 'Купить ремонтный набор'
        self.assertIsNone(choose(task, dict(old), answered=old))
        fresh = dict(old, updated_at=2.0)
        self.assertEqual(choose(task, fresh, answered=old), Action('shop_repair', 1))

    def test_tab_header(self):
        d = dialog('Магазин 24/7', 'Товар\tЦена\n1. Аптечка\t300 руб', 'Купить', style=5)
        self.assertEqual(choose('Купить аптечку', d), Action('shop_medkit', 0))

    def test_ambiguity(self):
        d = dialog('Магазин 24/7', '1. Аптечка 300 руб\n2. Аптечка 400 руб', 'Купить', style=2)
        self.assertIsNone(choose('Купить аптечку', d))

    def test_mine(self):
        d = dialog('Работа шахтёра', 'Вы хотите устроиться на работу шахтера?', 'Да', 'Нет')
        self.assertEqual(choose('Переодеться в рабочую форму', d), Action('mine_job', 0))
        self.assertIsNone(choose('Купить аптечку', d))

    def test_end(self):
        d = dialog('Рабочий день - Завершен', 'Рабочий день был завершен. Вы можете вернуться.', 'Хорошо')
        self.assertEqual(choose('Уволиться с работы и сдать форму', d), Action('mine_end', 0))
        self.assertIsNone(choose('Войти в шахту', d))

    def test_dispatch(self):
        api = Mock()
        api.is_connected.return_value = True
        api.SendDialogResponse.return_value = True
        self.assertTrue(execute(api, Action('shop_medkit', 1)))
        api.SendDialogResponse.assert_called_with(r=1, l=1)
        self.assertTrue(execute(api, Action('mine_job', 0)))
        api.SendDialogResponse.assert_called_with(r=1, i='')

    def test_disconnected(self):
        api = Mock()
        api.is_connected.return_value = False
        self.assertFalse(execute(api, Action('mine_job', 0)))
        api.SendDialogResponse.assert_not_called()


if __name__ == '__main__':
    unittest.main()
