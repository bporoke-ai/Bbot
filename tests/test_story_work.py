import unittest
from unittest.mock import Mock

from story_dialogs import execute
from story_paths import POINTS
from story_work import TutorialWork, FUEL, REPAIR, CANISTER, BELT, UNIFORM
from slava_slider import Slider, FRAME_BYTES


def dialog(title, text, b1="Да", b2="Нет", style=0):
    return dict(dialog_id=0, dialog_style=style, dialog_title=title, dialog_info=text,
                dialog_button1=b1, dialog_button2=b2)


class TestWork(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.getbotsyncstate.return_value = "onfoot"
        self.api.getbotinterior.return_value = 1
        self.api.getbottargetposition.return_value = None
        self.api.is_connected.return_value = True
        self.work = TutorialWork()

    def test_only_close_the_two_current_tutorial_hints_once(self):
        for task, hint in (("Ехать на заправку", 2), ("Выйти из магазина '24/7'", 24)):
            self.work.quest(task)
            session = Mock()
            self.work.ui(87, {"o": 1, "id": hint}, 1)
            self.assertEqual(self.work.hint_tick(session, 3), "story_hint_wait")
            self.work.ui(87, {"o": 1, "id": hint}, 3)
            self.assertEqual(self.work.hint_tick(session, 4), "story_hint_closed")
            self.work.ui(87, {"o": 1, "id": hint}, 5)
            self.assertIsNone(self.work.hint_tick(session, 9))
            session.send_json.assert_called_once()

    def test_cancel_stale_hint(self):
        self.work.quest("Ехать на заправку")
        for change in ({"c":1}, {"o":1,"id":24}):
            self.work.ui(87, {"o":1,"id":2}, 1)
            self.work.ui(87, change, 2)
            self.assertIsNone(self.work.hint_tick(None, 5))

    def test_only_ask_once_at_confirmed_sign(self):
        self.work.quest(REPAIR)
        self.api.getbotposition.return_value = POINTS["repair"][1]
        sign = dict(x=1547.13, y=414.24, z=1001.84, text="Список\nтоваров\n{FFCD00}Введите /buy")
        self.api.getall3dtextlabels.return_value = {1:dict(sign, text="Введи /other")}
        self.assertFalse(self.work.request_menu(self.api, False))
        self.api.getall3dtextlabels.return_value = {1:sign}
        self.assertFalse(self.work.request_menu(self.api, True))
        self.assertTrue(self.work.request_menu(self.api, False))
        self.work.quest(REPAIR)
        self.assertFalse(self.work.request_menu(self.api, False))
        self.api.sendchat.assert_called_once_with("/buy")

    def test_repair_requires_fresh_dialog_and_location(self):
        d = dialog("{0099FF}Магазин 24/7", "1. Аптечка\t300 руб\n6. Ремонтный набор\t{00CC00}790 руб",
                   "Купить", "", 4)
        self.work.quest(REPAIR)
        self.api.getbotposition.return_value = POINTS["repair"][1]
        pick = lambda: self.work.dialog_action(self.api, REPAIR, d, None, REPAIR)
        self.assertIsNone(pick())
        self.work.shown(*d.values())
        self.assertTrue(execute(self.api, pick()))
        self.api.SendDialogResponse.assert_called_once_with(r=1, l=1)
        self.api.getbotposition.return_value = (1, 2, 3)
        self.assertIsNone(pick())

    def test_canister_at_pump_rejects_changed_price(self):
        self.work.quest(CANISTER)
        self.api.getbotposition.return_value = POINTS["canister"][-1]
        self.api.getbotinterior.return_value = 0
        for price in (501, 500):
            d = dialog("{FFCD00}Покупка канистры",
                       f"{{FFFFFF}}Канистра на этой заправке стоит {price} руб\nВы хотите купить ее?")
            self.work.shown(*d.values())
            action = self.work.dialog_action(self.api, CANISTER, d, None, CANISTER)
            if price != 500:
                self.assertIsNone(action)
            else:
                self.assertTrue(execute(self.api, action))
        self.api.SendDialogResponse.assert_called_once_with(r=1, i="")
        self.assertNotIn("canister_next_task", self.work.report)

    def test_shift_after_hidden_panel(self):
        self.work.quest(BELT[0])
        self.api.getbotposition.return_value = POINTS["belt"][-1]
        d = dialog("{E0584B}Рабочий день - Завершен", "Рабочий день был завершён.", "Хорошо", "")
        self.work.shown(*d.values())
        self.assertIsNone(self.work.dialog_action(self.api, None, d, None, ""))
        self.assertEqual(self.work.dialog_action(self.api, None, d, None, BELT[0]).kind, "mine_end")
        self.work.message("Вы доставили руду {FFFF00}17 кг")
        self.work.quest("Уволиться с работы и сдать форму")
        self.work.message("Ваш рабочий день завершен. Было добыто 17 кг. руды и заработано 250 рублей.")
        self.assertEqual(self.work.report, dict(ore_delivered_kg=17, shift_ore_kg=17, shift_rubles=250))

    def test_progress_does_not_confirm_ore(self):
        self.work.quest(UNIFORM)
        for start, end in ((0, 50), (50, 100)):
            self.work.ui(31, dict(o=1, g=1, p_title="Раскопка руды", p_start=start, p_max=end, p_max_bar=100))
            self.work.ui(31, dict(o=1, g=2))
            self.assertEqual(self.work.waiting, "mine_wait_input")
            self.assertEqual(self.work.report, dict(mine_start=start, mine_target=end, mine_scale=100))
        self.work.quest(BELT[0])
        self.assertIsNone(self.work.waiting)
        self.assertTrue(self.work.report["ore_task_seen"])
        self.assertNotIn("ore_delivered_kg", self.work.report)

    def test_fuel_receipt_not_recommendation(self):
        self.work.quest(FUEL)
        self.work.ui(2, dict(o=1, h="Рекомендуемый тип топлива: [color=#ffc700]95[/color]", m=112))
        self.assertEqual(self.work.report, dict(recommended_octane=95))
        self.assertEqual(self.work.waiting, "fuel_wait_input")
        self.work.quest("Отъехать от заправки")
        line = "~w~Сумма: ~g~~h~0 rub~n~~w~Литров: ~b~107"
        self.work.game_text(line.encode("utf8").decode("cp1251"))
        self.assertEqual(self.work.report, dict(recommended_octane=95, fuel_next_task=True, fuel_cost=0,
                                                fuel_liters=107))


def sample(marker, start, button=True):
    frame = bytearray(FRAME_BYTES)
    for y in range(58, 72):
        offset = 3*(y*480+start)
        frame[offset:offset+180] = bytes((20,140,20))*60
        offset = 3*(y*480+marker)
        frame[offset:offset+9] = bytes((220,40,20))*3
    if button:
        for y in range(126,176,2):
            for x in range(372,400,6):
                offset = 3*(y*480+x)
                frame[offset:offset+3] = bytes((200,200,200))
    return frame


class TestSlider(unittest.TestCase):
    def test_two_different_bands_once_each(self):
        bar = Slider()
        for start in (110,210):
            for x in range(start-10,start+4,3):
                self.assertIsNone(bar.observe(sample(x,start)))
            press = bar.observe(sample(start+18, start))
            self.assertEqual(press.button, (387,151))
            self.assertTrue(press.left < press.marker < press.right)
            self.assertIsNone(bar.observe(sample(start+22,start)))
            for _ in range(9):
                self.assertIsNone(bar.observe(bytes(FRAME_BYTES)))

    def test_missing_button_and_stationary_marker(self):
        bar = Slider()
        for x in (104,120,125):
            self.assertIsNone(bar.observe(sample(x,100,False)))
        for _ in range(5):
            self.assertIsNone(bar.observe(sample(130,100)))
