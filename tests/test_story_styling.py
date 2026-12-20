import unittest
from unittest.mock import Mock
from story_styling import (StylingDrive, ROUTE, DESTINATION, is_task,
                           tutorial_paint_menu, PAINT, AFTER_PAINT_LINES)

class StylingTests(unittest.TestCase):
    def test_exact_task(self):
        self.assertTrue(is_task("Отправиться в Стайлинг-центр"))
        self.assertFalse(is_task("Отправиться в магазин 24/7"))

    def test_path(self):
        d = StylingDrive()
        d.quest("Отправиться в Стайлинг-центр")
        p = ROUTE[0]
        d.target({0: {"position": DESTINATION, "type": 85, "style": 0}})
        for target in (*ROUTE[1:-1], DESTINATION):
            self.assertEqual(d.next_point(p, False), target)
            self.assertIsNone(d.next_point(p, True))
            p = target
        self.assertIsNone(d.next_point(p, False))
        self.assertEqual(d.index, len(ROUTE))

    def test_bad_start(self):
        d = StylingDrive()
        self.assertIsNone(d.next_point((0,0,0), False))
        self.assertIsNotNone(d.error)

    def test_progress_and_line(self):
        d = StylingDrive()
        d.quest("Отправиться в Стайлинг-центр")
        api = Mock()
        api.is_connected.return_value = True
        session = Mock()
        session.send_json.return_value = True
        d.ui(114, {"o":1, "d":8, "t":"Дядя Слава: Алло! Только это, цвет посолидней подбери."}, 0, 0, ROUTE[0])
        self.assertEqual(d.line_due, 8)
        d.tick(api, session, {}, True, False, 8)
        session.send_json.assert_called_with(114, {"c":1}, packet_name="interface_npc_dialog_response")
        d.ui(13, {"o":1,"t":3,"i":"Прогресс сохранен","s":-1,"b":0}, 9, 0, ROUTE[0])
        self.assertFalse(d.arrival_seen)
        d.ui(13, {"o":1,"t":3,"i":"Прогресс сохранен","s":-1,"b":0}, 9, 0, DESTINATION)
        self.assertTrue(d.arrival_seen)
        d.tick(api, session, {}, True, False, 13)
        session.send_json.assert_called_with(13, {"b":0,"s":-1,"t":1}, packet_name="interface_notification_response")
        d.ui(28, {"o":1}, 15, 1, (1000,1502,1497))
        self.assertTrue(d.garage_seen)
        self.assertEqual(d.tick(api,session,{},True,False,16)[0],"styling_inside")

    def test_menu_open_before_interior_and_no_stale_purchase(self):
        d = StylingDrive()
        d.quest("Отправиться в Стайлинг-центр")
        api, session = Mock(), Mock()
        api.is_connected.return_value = True
        api.getbotinterior.return_value = 0
        session.send_json.return_value = True
        menu = {"o":1,"s":712}
        d.ui(28,menu,1,0,DESTINATION)
        self.assertFalse(d.garage_seen)
        d.arrival_seen = True
        d.ui(28,menu,2,0,DESTINATION)
        self.assertTrue(d.garage_seen)
        d.tick(api,session,{},True,False,6)
        session.send_json.assert_not_called()
        d.ui(28,{"c":1},7,0,DESTINATION)
        api.getbotinterior.return_value = 1
        d.tick(api,session,{},True,False,8)
        session.send_json.assert_not_called()
        d.ui(28,menu,9,1,DESTINATION)
        d.tick(api,session,{},True,False,12)
        session.send_json.assert_called_once_with(28, PAINT, packet_name="interface_tutorial_paint")

    def test_paint_and_after_call(self):
        d = StylingDrive()
        d.quest("Отправиться в Стайлинг-центр")
        d.arrival_seen = True
        api, session = Mock(), Mock()
        api.is_connected.return_value = True
        api.getbotinterior.return_value = 1
        session.send_json.return_value = True
        menu = {"o":1,"w":0,"m":200,"n":"Chevrolet Niva","s":485,"j":0}
        self.assertTrue(tutorial_paint_menu(menu))
        self.assertTrue(tutorial_paint_menu(dict(menu,s=712,n="Нива",extra=1)))
        self.assertTrue(tutorial_paint_menu({"o":1}))
        self.assertFalse(tutorial_paint_menu(dict(menu,price=50)))
        self.assertFalse(tutorial_paint_menu({"o":1,"cost":"unknown"}))
        self.assertFalse(tutorial_paint_menu({"c":1}))
        d.ui(28,dict(menu,price=50),0,1,(1000,1502,1497))
        d.tick(api,session,{},True,False,10)
        session.send_json.assert_not_called()
        d.ui(28,dict(menu,s=712,n="Нива",extra=1),11,1,(1000,1502,1497))
        d.tick(api,session,{},True,False,14)
        session.send_json.assert_called_once_with(28, PAINT, packet_name="interface_tutorial_paint")
        d.tick(api,session,{},True,False,15)
        self.assertEqual(session.send_json.call_count,1)
        d.ui(28,{"c":1},16,1,(1000,1502,1497))
        d.ui(65,{"o":1,"t":2,"h":"Дядя Слава","b":"Ответить"},17,1,DESTINATION)
        d.tick(api,session,{},True,False,18)
        self.assertEqual(session.send_json.call_count,1)
        api.getbotinterior.return_value = 0
        d.tick(api,session,{},False,False,19)
        session.send_json.assert_called_with(65,{"b":1,"t":2},packet_name="interface_call_notification_response")
        for idx,line in enumerate(AFTER_PAINT_LINES):
            now = 20 + idx * 6
            d.ui(114,{"o":1,"d":5,"t":line},now,0,DESTINATION)
            d.tick(api,session,{},False,False,now+5)
            session.send_json.assert_called_with(114,{"c":1},packet_name="interface_npc_dialog_response")
        self.assertEqual(d.after_line_index,3)
        d.quest("Ехать на заправку")
        self.assertFalse(d.active)

if __name__ == "__main__":
    unittest.main()
