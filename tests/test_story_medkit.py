import unittest
from unittest.mock import Mock
from story_medkit import FirstShop, medkit_slot, exit_pickup, BUY, USE, EXIT, DOOR, LINES

class MedkitTests(unittest.TestCase):
    def test_recorded_approach_without_pickup_never_activates_exit(self):
        from story_paths import POINTS
        api = Mock()
        api.getbotinterior.return_value = 1
        api.getbotsyncstate.return_value = "onfoot"
        api.getbottargetposition.return_value = None
        api.GetDialog.return_value = None
        api.getallpickups.return_value = {}
        shop = FirstShop()
        for task, path in ((BUY, "medkit"), (EXIT, "first_exit")):
            shop.quest(task)
            api.getbotposition.return_value = POINTS[path][0]
            shop.tick(api, Mock(), {}, False, 0)
            self.assertEqual(api.MoveToCoord.call_args.args, POINTS[path][-1])
        self.assertEqual(api.MoveToCoord.call_count, 2)
        api.SendPickup.assert_not_called()

    def test_inventory_live_slot(self):
        d = {"o":1,"i":0,"it":[58,1,0,0,0,22,1,6,0,0]}
        self.assertEqual(medkit_slot(d),6)
        self.assertIsNone(medkit_slot(dict(d,i=1)))
        self.assertIsNone(medkit_slot(dict(d,it=[22,1,6])))

    def test_invalidated_slot_cannot_be_used_on_a_timer(self):
        own = dict(o=1, i=0, it=[22, 1, 4, 0, 0])
        for event in ({"c": 1}, dict(own, c=1), dict(own, i=False), dict(own, i=1),
                      {"o": 1}, {"it": []}, *({"t": n} for n in (16, 17, 18, 19, 23, 34))):
            with self.subTest(event=event):
                api, session = Mock(), Mock()
                api.getbotinterior.return_value = 1
                api.getbotsyncstate.return_value = "onfoot"
                api.getbotposition.return_value = DOOR
                api.getbottargetposition.return_value = None
                shop = FirstShop()
                shop.quest(BUY)
                shop.quest(USE)
                shop.tick(api, session, {}, False, 0)
                shop.ui(33, own, 1, 1)
                shop.ui(33, event, 2, 1)
                shop.tick(api, session, {}, False, 3)
                shop.ui(33, dict(own, it=[22, 1, 9, 0, 0]), 4, 1)
                shop.tick(api, session, {}, False, 5)
                session.send_json.assert_not_called()
                shop.tick(api, session, {}, False, 6)
                shop.tick(api, session, {}, False, 7)
                session.send_json.assert_called_once_with(
                    33, {"t": 19, "ga": 22, "s": 9, "os": 9}, packet_name="interface_medkit_use")

    def test_pickup_live_id(self):
        x,y,z = DOOR
        row = dict(model_id=19132,spawn_type=23,x=x,y=y,z=z)
        self.assertEqual(exit_pickup({77:row}),(77,DOOR))
        self.assertIsNone(exit_pickup({77:row,78:row}))
        self.assertIsNone(exit_pickup({77:dict(row,model_id=1314)}))
    def test_flow(self):
        f=FirstShop()
        api=Mock()
        api.is_connected.return_value=True
        api.getbotinterior.return_value=1
        api.getbotsyncstate.return_value="onfoot"
        api.getbotposition.return_value=DOOR
        api.getbottargetposition.return_value=None
        api.GetDialog.return_value={"dialog_id":5,"dialog_style":2,"dialog_title":"Магазин 24/7","dialog_button1":"Купить","dialog_info":"1. Телефон\n2. Аптечка"}
        session=Mock()
        session.send_json.return_value=True
        api.SendDialogResponse.return_value=True
        f.quest(BUY)
        f.tick(api,session,{},False,0)
        api.SendDialogResponse.assert_called_once_with(r=1,l=1)
        f.ui(87,{"o":1,"id":22},1,1)
        f.tick(api,session,{},False,4)
        session.send_json.assert_called_with(87,{"c":1},packet_name="interface_medkit_hint_close")
        f.quest(USE)
        f.tick(api,session,{},False,5)
        api.open_inventory.assert_called_once()
        f.ui(33,{"o":1,"i":0,"it":[22,1,4,0,0]},6,1)
        f.tick(api,session,{},False,8)
        session.send_json.assert_called_with(33,{"ga":22,"os":4,"s":4,"t":19},packet_name="interface_medkit_use")
        f.quest(EXIT)
        x,y,z=DOOR
        api.getallpickups.return_value={99:dict(model_id=19132,spawn_type=23,x=x,y=y,z=z)}
        f.tick(api,session,{},False,9)
        f.tick(api,session,{},False,10)
        api.SendPickup.assert_called_once_with(99)
        api.getbotinterior.return_value=0
        f.ui(65,{"o":1,"t":2,"h":"Дядя Слава","b":"Ответить"},11,0)
        f.tick(api,session,{},False,11)
        for k,line in enumerate(LINES):
            f.ui(114,{"o":1,"t":line,"d":5},12+6*k,0)
            f.tick(api,session,{},False,17+6*k)
        self.assertEqual(f.line_index,3)
        f.quest("Сесть в автомобиль")
        self.assertFalse(f.active)
if __name__ == "__main__":
    unittest.main()
