import unittest
from story_actions import StoryActions, fuel_quote, named_inventory_item, dialog_choice
from story_guard import StoryGuard, MILESTONES

class API:
    def __init__(self): self.calls = []
    def open_inventory(self): self.calls.append(("open",)); return True
    def inventory_action(self, item, action, position):
        self.calls.append(("item",item,action,position)); return True
    def setbotfood(self, item): self.calls.append(("food",item)); return True
    def pay_story_fuel(self, grade, liters, total):
        self.calls.append(("fuel",grade,liters,total)); return True

class ExtraActionsTests(unittest.TestCase):
    def test_generic_inventory_never_handles_medkit_even_with_old_config(self):
        api = API()
        actions = StoryActions({"medkit": {"id": 123, "id_key": "ga", "slot_key": "s"}})
        actions.tick_inventory(api, "medkit_use", None, False)
        for items in ([{"name": "Аптечка", "ga": 123, "s": 4}], [22, 1, 4, 0, 0]):
            actions.tick_inventory(api, "medkit_use", items, True)
        self.assertEqual(api.calls, [])
        self.assertIsNone(dialog_choice("medkit_buy", dict(dialog_id=5, dialog_style=2,
            dialog_title="Магазин 24/7", dialog_button1="Купить", dialog_info="Аптечка 300 руб")))

    def test_ambiguous_or_conflicting_item(self):
        item={"name":"Ремонтный набор","ga":123,"s":4}
        self.assertIsNone(named_inventory_item([item,item],"ремонтный набор",None))
        self.assertIsNone(named_inventory_item([dict(item,id=124)],"ремонтный набор",None))
        self.assertIsNone(named_inventory_item([{"ga":123,"s":4}],"ремонтный набор",None))
    def test_optional_items_only_on_matching_stage(self):
        api=API(); a=StoryActions()
        items=[{"name":"Ремонтный набор","ga":9,"s":3}]
        a.tick_inventory(api,"repair_buy",items,True)
        self.assertEqual(api.calls,[])
        a.tick_inventory(api,"repair_use",items,True)
        a.enter("exit_second_shop")
        a.tick_inventory(api,"repair_use",items,True)
        self.assertEqual(api.calls,[("item",9,19,3)])
    def test_optional_guard_does_not_skip(self):
        g=StoryGuard()
        g.observe("Использовать ремонтный набор")
        self.assertFalse(g.allowed)
        for stage in MILESTONES:
            g.observe(stage["task"])
            if stage["id"]=="repair_buy": break
        idx=g.index
        g.observe("Использовать ремонтный набор")
        self.assertEqual(g.snapshot()["stage_id"],"repair_use")
        self.assertEqual(g.index,idx)
        g.observe(MILESTONES[idx+1]["task"])
        self.assertEqual(g.index,idx+1)
    def test_food_only_game_currency_once(self):
        api=API(); a=StoryActions()
        menu=[{"name":"Хот-дог","id":9,"price":40,"currency":"RUB_GAME"},
              {"name":"Чай","id":2,"price":5,"currency":"RUB_GAME"},
              {"name":"Пирожок","id":3,"price":1,"currency":"BC"}]
        a.tick_food(api,"kiosk",menu)
        a.tick_food(api,"kiosk",menu)
        self.assertEqual(api.calls,[("food",9)])
    def test_fuel_quote_and_once(self):
        api=API(); a=StoryActions()
        menu={"currency":"RUB_GAME","recommended":"АИ-95","liters":112,"unit_price":25,"total":2800}
        self.assertEqual(fuel_quote(menu,5000),("АИ-95",112,2800))
        a.tick_fuel(api,"refuel",menu,False)
        self.assertEqual(api.calls,[])
        a.tick_fuel(api,"refuel",menu,True)
        a.tick_fuel(api,"leave_fuel",menu,True)
        self.assertEqual(api.calls,[("fuel","АИ-95",112,2800)])
        self.assertIsNone(fuel_quote(dict(menu,total=2801),5000))
        self.assertIsNone(fuel_quote(dict(menu,currency="BC"),5000))
        self.assertIsNone(fuel_quote(menu,1000))
    def test_fuel_adapter_absent_no_send(self):
        a=StoryActions()
        menu={"currency":"RUB_GAME","recommended":"АИ-95","liters":112,"unit_price":25,"total":2800}
        a.tick_fuel(object(),"refuel",menu,True)
        self.assertFalse(a.fuel_requested)
    def test_final_reward_dialog(self):
        d={"dialog_id":1,"dialog_title":"Награда","dialog_info":"Вы получили награду за прохождение обучения:",
           "dialog_button1":"Отлично","dialog_button2":"","dialog_style":0}
        self.assertEqual(dialog_choice("gift",d),{"r":1,"i":""})
        self.assertIsNone(dialog_choice("repair_use",d))
