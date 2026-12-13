import unittest
from story_actions import StoryActions

class API:
    def __init__(self): self.calls = []
    def select_story_color(self, color): self.calls.append(("color",color)); return True
    def buy_story_color(self, color, price): self.calls.append(("buy",color,price)); return True
    def select_story_fuel(self, grade): self.calls.append(("grade",grade)); return True
    def pay_story_fuel(self, grade, liters, total):
        self.calls.append(("pay",grade,liters,total)); return True

def style(**updates):
    return dict({"open":True,"title":"Стайлинг центр","currency":"RUB_GAME",
                 "colors":[{"id":7,"rgb":[0,0,0],"price":0},
                           {"id":9,"rgb":[255,255,255],"price":0}],
                 "selected_id":9,"total":0},**updates)

def fuel(**updates):
    return dict({"open":True,"currency":"RUB_GAME","recommended":"АИ-95",
                 "selected":"АИ-92","liters":112,"unit_price":25,"total":2800},**updates)

class StylingFuelTests(unittest.TestCase):
    def test_select_then_buy_after_confirmation_only_once(self):
        a=StoryActions(); api=API()
        for menu in [style(),style(),style(selected_id=7),style(selected_id=7)]:
            a.tick_styling(api,"drive_style",menu,True)
        self.assertEqual(api.calls,[("color",7),("buy",7,0)])
    def test_wrong_stage_closed_menu_or_moving(self):
        a=StoryActions(); api=API()
        a.tick_styling(api,"drive_fuel",style(),True)
        a.tick_styling(api,"drive_style",style(open=False),True)
        a.tick_styling(api,"drive_style",style(),False)
        self.assertEqual(api.calls,[])
    def test_no_paid_or_ambiguous_color(self):
        a=StoryActions(); api=API()
        a.tick_styling(api,"drive_style",style(selected_id=7,total=1),True)
        a.tick_styling(api,"drive_style",style(currency="BC"),True)
        a.tick_styling(api,"drive_style",style(colors=[{"id":1,"rgb":[0,0,0],"price":1}]),True)
        a.tick_styling(api,"drive_style",style(colors=[{"id":1,"rgb":[0,0,0],"price":0},
                                                       {"id":2,"rgb":[0,0,0],"price":0}]),True)
        self.assertEqual(api.calls,[])
    def test_fuel_select_then_pay_once(self):
        a=StoryActions(); api=API()
        for menu in [fuel(),fuel(),fuel(selected="АИ-95"),fuel(selected="АИ-95")]:
            a.tick_fuel(api,"refuel",menu,True)
        self.assertEqual(api.calls,[("grade","АИ-95"),("pay","АИ-95",112,2800)])
    def test_fuel_changed_price_and_closed_menu(self):
        a=StoryActions(); api=API()
        a.tick_fuel(api,"refuel",fuel(open=False),True)
        a.tick_fuel(api,"refuel",fuel(total=2801,selected="АИ-95"),True)
        a.tick_fuel(api,"refuel",fuel(currency="BC"),True)
        self.assertEqual(api.calls,[])
    def test_no_adapter_no_purchase(self):
        a=StoryActions()
        a.tick_styling(object(),"drive_style",style(selected_id=7),True)
        self.assertNotIn("style_buy",a.sent)
        a.tick_fuel(object(),"refuel",fuel(selected="АИ-95"),True)
        self.assertFalse(a.fuel_requested)

if __name__ == "__main__": unittest.main()
