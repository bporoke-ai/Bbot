import unittest
from unittest.mock import patch
from story_actions import StoryActions, RouteRunner, dialog_choice, foreman_answer

def dialog(title, text, b1="Купить", b2="", style=2):
    return {"dialog_id":1, "dialog_title":title, "dialog_info":text,
            "dialog_button1":b1, "dialog_button2":b2, "dialog_style":style}
class API:
    INVENTORY_ITEM_ACTIONS = {19: "use_item"}
    def __init__(self):
        self.calls=[]
        self.dialog=None
        self.target=None
    def GetDialog(self): return self.dialog
    def SendDialogResponse(self,**kwargs): self.calls.append(("dialog",kwargs)); return True
    def open_inventory(self): self.calls.append(("inventory",)); return True
    def inventory_action(self,*args,**kwargs): self.calls.append(("use",args,kwargs)); return True
    def CaseOpen(self,*args,**kwargs): self.calls.append(("case",args,kwargs)); return True
    def CaseCollectReward(self,*args): self.calls.append(("collect",args)); return True
    def MoveToCoord(self,*args,**kwargs): self.calls.append(("move",args,kwargs)); self.target=args; return 1
    def getbottargetposition(self): return self.target

class ActionsTests(unittest.TestCase):
    def test_store_named_row_and_duplicate_protection(self):
        api=API(); a=StoryActions()
        api.dialog=dialog("Магазин 24/7","1. Телефон\t2100 руб\n2. Аптечка\t300 руб")
        self.assertIsNotNone(a.tick_dialog(api,"medkit_buy",api.dialog))
        a.tick_dialog(api,"medkit_buy",api.dialog)
        self.assertEqual(api.calls,[("dialog",{"r":1,"l":1})])
    def test_repair_tabular(self):
        d=dialog("Магазин 24/7","Название\tЦена\n5. Билет\t400\n6. Ремонтный набор\t750",style=5)
        self.assertEqual(dialog_choice("repair_buy",d),{"r":1,"l":1})
    def test_canister_yes(self):
        d=dialog("Покупка канистры","Канистра на этой заправке стоит 500 руб\nВы хотите купить ее?","Да","Нет",0)
        self.assertEqual(dialog_choice("canister",d),{"r":1,"i":""})
        for value in ("1 500", "1.500", "500 руб + 500", "500 BC", "-500"):
            changed = dict(d, dialog_info=d["dialog_info"].replace("500", value))
            self.assertIsNone(dialog_choice("canister", changed), value)

    def test_repair_kit_price_from_second_shop(self):
        d = dialog("Магазин 24/7", "5. Лотерейный билет\t400 руб\n6. Ремонтный набор\t790 руб")
        self.assertEqual(dialog_choice("repair_buy", d), {"r": 1, "l": 1})
        for price in ("791", "0", "1 790", "790 BC", "790 руб\n7. Ремонтный набор 900"):
            changed = dict(d, dialog_info=d["dialog_info"].replace("790", price))
            self.assertIsNone(dialog_choice("repair_buy", changed), price)
    def test_never_skip(self):
        d=dialog("Покупка канистры","Купить канистру? Сократить поездку?","Да","Нет",0)
        self.assertIsNone(dialog_choice("canister",d))
    def test_unknown_ambiguous_stale(self):
        d=dialog("Магазин 24/7","1. Аптечка\t300\n2. Аптечка\t400")
        self.assertIsNone(dialog_choice("medkit_buy",d))
        api=API(); a=StoryActions()
        a.tick_dialog(api,"medkit_buy",dialog("Магазин 24/7","Аптечка"))
        self.assertEqual(api.calls,[])
    def test_work_and_foreman(self):
        d=dialog("Работа шахтера","Вы хотите устроиться на работу шахтера?","Да","Нет",0)
        self.assertEqual(dialog_choice("uniform",d),{"r":1,"i":""})
        self.assertEqual(foreman_answer("enter_mine",("Прораб - Кириллыч","Давай я тебе устрою экскурсию?",[{"text":"Да","key":2}])),2)
    def test_inventory_requires_real_mapping(self):
        api=API(); a=StoryActions()
        a.tick_inventory(api,"medkit_use",[],False)
        a.tick_inventory(api,"medkit_use",[],False)
        a.tick_inventory(api,"medkit_use",[{"id":123,"slot":4}],True)
        self.assertEqual(api.calls,[("inventory",)])
        a=StoryActions({"medkit":{"id":123,"id_key":"id","slot_key":"slot"}})
        items = [{"id":123,"slot":4}]
        with patch("time.monotonic", return_value=0) as clock:
            for clock.return_value in (0, 2, 4):
                a.tick_inventory(api, "medkit_use", items, True)
        self.assertEqual(api.calls[-1],("use",(123,19),{"position":4}))
    def test_cases_never_purchase_when_not_owned(self):
        api=API(); a=StoryActions({"tutorial_case_id":42})
        a.tick_case(api,"gift",[{"case_id":42,"count":0}],[])
        self.assertEqual(api.calls,[])
        a.tick_case(api,"gift",[{"case_id":42,"count":1}],[])
        a.tick_case(api,"gift",[{"case_id":42,"count":1}],[])
        a.tick_case(api,"gift",[],[4,5])
        a.tick_case(api,"gift",[],[4,5])
        self.assertEqual(api.calls,[("case",(42,),{"skip_animation":False}),("collect",([4,5],))])
    def test_unknown_case_no_action(self):
        api=API(); a=StoryActions()
        a.tick_case(api,"gift",[{"case_id":42,"count":1}],[])
        self.assertEqual(api.calls,[])
    def test_route_order(self):
        api=API(); r=RouteRunner([[0,0,0],[10,0,0],[20,0,0]])
        r.tick(api,(0,0,0),False,True)
        r.tick(api,(0,0,0),False,True)
        self.assertEqual(api.calls[0][1],(10,0,0))
        r.tick(api,(10,0,0),True,True)
        self.assertEqual(r.index,1)
        r.tick(api,(10,0,0),False,True)
        r.tick(api,(10,0,0),False,True)
        self.assertEqual(api.calls[1][1],(20,0,0))
        r.tick(api,(20,0,0),False,True)
        self.assertTrue(r.finished)
    def test_route_no_midpoint_or_large_gap(self):
        api=API(); r=RouteRunner([[0,0,0],[10,0,0],[20,0,0]])
        r.tick(api,(10,0,0),False,True)
        self.assertTrue(r.failed)
        self.assertTrue(RouteRunner([[0,0,0],[100,0,0]]).failed)
        self.assertEqual(api.calls,[])
    def test_route_no_data(self):
        api=API(); a=StoryActions()
        a.tick_route(api,"drive_shop",(0,0,0),True)
        self.assertEqual(api.calls,[])
    def test_mine_requires_job_and_unique_marker(self):
        api=API(); a=StoryActions()
        labels=[{"text":"Место добычи руды","position":[1,2,0]}]
        a.tick_mine(api,"uniform",labels,(0,0,0),True)
        self.assertEqual(api.calls,[])
        api.dialog=dialog("Работа шахтера","Вы хотите устроиться на работу шахтера?","Да","Нет",0)
        a.tick_dialog(api,"uniform",api.dialog)
        a.tick_mine(api,"uniform",labels,(0,0,0),True)
        self.assertEqual(api.calls[-1][0],"move")
    def test_disconnect_is_terminal(self):
        api=API(); a=StoryActions()
        a.disconnect()
        a.tick_inventory(api,"medkit_use",[],False)
        self.assertEqual(api.calls,[])
