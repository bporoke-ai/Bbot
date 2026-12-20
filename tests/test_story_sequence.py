"""Offline replay of the opening quests. No network or game assets required."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, call, patch

import rakbot
from slava_routes import ROUTES
from story_actions import StoryActions, dialog_choice
from story_guard import MILESTONES
from story_interfaces import StoryMenus
from story_kiosk import GUIDE_CLOSE_PACKET, KioskRun, PATH, START
from story_routes import routes
from story_transport import PARKING, StoryTransport

IDS = NS(AUTH=38, PASSWORD=50, SPAWN_SELECT=50, NOTIFICATION=13, DIALOG_MENU=10,
         NPC_DIALOG=63, DIALOG_NPC=114, SHOP_FOOD=3, CASES=73, INVENTORY=33,
         CINEMATIC=76, REWARD=74, QUEST_TASK=39, CALL_NOTIFICATION=65)
FOOD = [dict(name="Хот-Дог", id=21, price=120), dict(name="Сосиска в тесте", id=42, price=580)]
PARK = dict(dialog_id=7, dialog_style=5, dialog_title="Вызов транспорта",
            dialog_info="номер\tназвание\tстоимость\tвзаимодействие\n1.\tЛасточка дяди Славы\tБесплатно\tвызвать",
            dialog_button1="Выбрать", dialog_button2="")


class StorySequence(unittest.TestCase):
    def test_levelup_kiosk(self):
        for body, expected in [
                (dict(items=FOOD), 42),
                (dict(items=[dict(FOOD[0],price=1200)]), 21),
                (dict(currency="BC",items=FOOD), None),
                (dict(items=[dict(FOOD[0],donate=True)]), None),
                (dict(items=[]), None),
                ({}, 8)]:
            api = Mock()
            api.GetDialog.return_value = None
            run, actions = KioskRun(), StoryActions.load(levelup_story=True)
            run.receive(dict(body, o=1))
            run.opened_at -= 4
            for _ in range(2):
                actions.tick_kiosk(api, run, {}, [], None, True)
            if expected:
                api.setbotfood.assert_called_once_with(expected)
            else:
                api.setbotfood.assert_not_called()

    def test_bottom_button_requires_live_food_title_and_unique_control(self):
        for title, keys, expected in [("Еда и голод", [4], True), ("Магазин", [4], False),
                                      ("Еда и голод", [4, 5], False)]:
            api = Mock()
            api.GetDialog.return_value = None
            live = {2: dict(text=title), **{k:dict(x=320,y=412,selectable=True,text="") for k in keys}}
            api.gettextdraw.side_effect = live.get
            draws = {2: ("Еда и голод",False), **{k:("",True) for k in keys}}
            run, actions = KioskRun(), StoryActions.load(levelup_story=True)
            for _ in range(2):
                actions.tick_kiosk(api, run, {}, [], None, False, draws=draws)
            if expected:
                api.sendClickTextdraw.assert_called_once_with(4)
            else:
                api.sendClickTextdraw.assert_not_called()
            api.setbotfood.assert_not_called()

    def test_free_story_vehicle_only(self):
        self.assertEqual(dialog_choice("parking", PARK), {"r":1, "l":0})
        for name in ["платно", "500 рублей"]:
            self.assertIsNone(dialog_choice("parking", dict(PARK,
                dialog_info=PARK["dialog_info"].replace("Бесплатно",name))))
        api = Mock()
        api.getbotinterior.return_value = 0
        api.getbotposition.return_value = (0,0,0)
        api.getbottargetposition.return_value = None
        actions = StoryActions()
        actions.enter("enter_first")
        car = StoryTransport()
        car.before_call = {22}
        api.getallvehicles.return_value = {22: dict(vehicle_id=22,model_id=1,x=1,y=0,z=0)}
        car.enter(actions, api, "enter_first", (1,0,0), {})
        api.setbotvehicle.assert_not_called()

    def test_retry_only_after_close_at_live_counter(self):
        api = Mock()
        api.GetDialog.return_value = api.getbottargetposition.return_value = None
        api.getbotposition.return_value = (1,2,3)
        api.getbotsyncstate.return_value = "onfoot"
        api.getallpickups.return_value = {14: dict(x=1,y=2,z=3)}
        run, actions = KioskRun(), StoryActions.load(levelup_story=True)
        run.standing_at, run.last_pickup, run.last_button = (1,2,3), 14, 18
        run.receive_guide(dict(o=1,id=23))
        with patch("time.monotonic", return_value=1):
            actions.tick_kiosk(api, run, {}, [], None, True)
        self.assertIsNone(run.retry_menu(api, 5))
        run.receive_guide(dict(c=1))
        for now in (3, 5, 9, 15):
            with patch("time.monotonic", return_value=now):
                actions.tick_kiosk(api, run, {}, [], None, True)
        api.pickup_interact.assert_called_once_with(18)
        api.setbotfood.assert_not_called()
        run.receive(dict(o=1,items=FOOD))
        actions.tick_kiosk(api, run, {}, [], None, True)
        api.setbotfood.assert_called_once_with(42)

    def test_slava_phone_call(self):
        menus = StoryMenus()
        call = dict(o=1, h="Дядя Слава", b="Ответить", s="Нажмите 'Ответить' для ответа на звонок дяди Славы.", t=2)
        menus.enter("kiosk")
        menus.receive(IDS.CALL_NOTIFICATION, call, IDS)
        self.assertIsNone(menus.slava_call)
        menus.enter("exit_shop")
        menus.receive(IDS.CALL_NOTIFICATION, call, IDS)
        self.assertEqual(menus.slava_call,2)
        menus.receive(IDS.CALL_NOTIFICATION, dict(call,h="Другой игрок"), IDS)
        self.assertIsNone(menus.slava_call)
        menus.receive(IDS.CALL_NOTIFICATION, call, IDS)
        menus.receive(IDS.CALL_NOTIFICATION, dict(c=1), IDS)
        self.assertIsNone(menus.slava_call)

    def test_both_callers_on_road_and_reject_unrelated_calls(self):
        menus, api = StoryMenus(), Mock()
        menus.enter("drive_shop")
        phone = dict(o=1, h="Дядя Михалыч", s="Нажмите 'Ответить' для ответа на звонок дяди Михалыча.",
                     b="Ответить", t=2)
        for change in (dict(h="Игрок"), dict(b="Купить"), dict(t=True), dict(s="Звонок дяди Славы")):
            menus.receive(65, dict(phone, **change), IDS)
            self.assertIsNone(menus.next_prompt())
        for name, caller in (("Дядя Михалыч", "дяди Михалыча"), ("Дядя Слава", "дяди Славы")):
            data = dict(phone, h=name, s="Нажмите 'Ответить' для ответа на звонок " + caller)
            menus.receive(65, data, IDS)
            prompt = menus.next_prompt()
            prompt.sent = True
            prompt.send(api)
            menus.receive(65, data, IDS)
            self.assertIsNone(menus.next_prompt())
            menus.receive(65, dict(c=1), IDS)
        self.assertEqual(api.send_call_notification_response.call_args_list,
                         [call(notification_type=2, button=1)] * 2)

    def test_guides_survive_early_open_and_each_page_closes_once(self):
        menus, api = StoryMenus(), Mock()
        menus.enter("parking")
        menus.receive(87, dict(o=1, id=21), IDS)
        menus.enter("enter_first")
        self.assertIsNotNone(menus.next_prompt())
        for guide in (dict(o=1, id=21), dict(o=1, id=21, page=2), dict(o=1, id="42")):
            menus.receive(87, guide, IDS)
            prompt = menus.next_prompt()
            self.assertIsNotNone(prompt)
            prompt.sent = True
            prompt.send(api)
            menus.receive(87, guide, IDS)
            self.assertIsNone(menus.next_prompt())
        menus.receive(87, dict(c=1), IDS)
        menus.receive(87, dict(o=1, id="42"), IDS)
        self.assertIsNotNone(menus.next_prompt())
        menus.receive(87, dict(c=1), IDS)
        self.assertIsNone(menus.next_prompt())
        self.assertEqual(api.session.send_json.call_args_list, [call(87, {"c": 1}, packet_name=GUIDE_CLOSE_PACKET)] * 3)

    def test_dismiss_only_known_banners_and_ignore_trade_inventory(self):
        menus, api = StoryMenus(), Mock()
        menus.enter("medkit_use")
        menus.receive(13, dict(o=1, t=3, i="Цель изменена", b=1, s=-1), IDS)
        menus.receive(13, dict(o=1, t=3, i="Пропустить обучение?", k="Да", b=0, s=2), IDS)
        prompt = menus.next_prompt()
        prompt.sent = True
        prompt.send(api)
        api.send_notification_response.assert_called_once_with(c=13, notification_type=1, notification_s=-1, button=1)
        self.assertIsNone(menus.next_prompt())
        menus.receive(33, dict(o=1, i=0, it=[22, 1, 4, 0, 0]), IDS)
        self.assertIsNotNone(menus.inventory)
        menus.receive(33, dict(o=1, i=1, it=[22, 1, 4, 0, 0]), IDS)
        self.assertIsNone(menus.inventory)

    @unittest.skipUnless((rakbot.ENGINE / "bot.py").is_file(), "requires cached PyRakBR")
    def test_medkit_with_pinned_engine_and_mock_transport(self):
        # Exercise the pinned API without creating sockets or contacting a server.
        with patch.object(sys, "path", [str(rakbot.ENGINE), *sys.path]), patch.dict(sys.modules):
            from samp.api import BotAPI
            from samp.interfaces import InterfaceID
            session = Mock()
            session.connected = True
            session.players.bot.health = 50
            session.send_json.return_value = True
            api = BotAPI(session)
            actions, menus = StoryActions(), StoryMenus()
            menus.enter("medkit_use")

            def tick():
                actions.tick_inventory(api, menus.stage, menus.inventory, menus.inventory_open)

            with patch.object(api, "sendchat", wraps=api.sendchat) as chat:
                tick()
                tick()
                chat.assert_called_once_with("/inv")
            menus.receive(33, dict(o=1, i=0, it=[58, 1, 0, 0, 0, 22, 1, 7, 0, 0]), InterfaceID)
            with patch("time.monotonic", return_value=0) as clock:
                tick()
                self.assertIn("удерживаю слот 7", actions.status)
                self.assertEqual(actions.medkit_press.menu, {})
                clock.return_value = 1.99
                tick()
                self.assertEqual(actions.medkit_press.menu, {})
                clock.return_value = 2
                tick()
                self.assertIn("«Использовать»", actions.status)
                self.assertEqual(actions.medkit_press.menu, {"Использовать": 19, "Удалить": 18})
                clock.return_value = 3.99
                tick()
                session.send_json.assert_not_called()
                self.assertIsNone(actions.medkit)
                clock.return_value = 4
                tick()
                self.assertIsNone(actions.medkit_press)
                self.assertIsNotNone(actions.medkit)
                self.assertFalse(actions.medkit.notice)
            menus.receive(33, dict(t=19), InterfaceID)
            menus.receive(33, dict(c=1), InterfaceID)
            tick()
            session.send_json.assert_called_once_with(33, {"t": 19, "ga": 22, "s": 7, "os": 7})
            self.assertEqual(session.players.bot.health, 50)

    def test_trade_close_and_partial_inventory_changes_invalidate_slots(self):
        menus = StoryMenus()
        menus.enter("medkit_use")
        own = dict(o=1, i=0, it=[22, 1, 4, 0, 0])
        for data in (dict(t=17), dict(t=19), dict(t=23), dict(t=18), dict(o=1, i=1),
                     dict(o=1, i=0), dict(o=1, i=False, it=own["it"]), dict(it=[])):
            menus.receive(33, own, IDS)
            menus.receive(33, data, IDS)
            self.assertTrue(menus.inventory_open)
            self.assertIsNone(menus.inventory)
        for data in (dict(t=16), dict(t=34), dict(c=1), dict(own, c=1)):
            menus.receive(33, own, IDS)
            menus.receive(33, data, IDS)
            self.assertFalse(menus.inventory_open)
            self.assertIsNone(menus.inventory)

    def test_only_game_medkit_banner_counts_as_use_notice(self):
        menus = StoryMenus()
        menus.enter("medkit_use")
        banner = dict(o=1, t=3, i="Вы использовали аптечку. Здоровье пополнено на 60 единиц.")
        for changed in (dict(c=1), dict(t=5), dict(k="Да"), dict(i="Цель изменена")):
            menus.receive(13, dict(banner, **changed), IDS)
            self.assertFalse(menus.medkit_notice)
        menus.receive(13, banner, IDS)
        menus.enter("exit_shop")
        self.assertTrue(menus.medkit_notice)
        menus.enter("enter_style_car")
        self.assertFalse(menus.medkit_notice)

    def test_leave_only_assigned_car_at_destination(self):
        api = Mock()
        api.getbotinterior.return_value = 0
        api.getbotposition.return_value = (0,0,0)
        api.getbottargetposition.return_value = None
        car, actions = StoryTransport(), StoryActions()
        car.car = (31,7)
        actions.enter("drive_shop")
        self.assertFalse(car.at_destination(api, dict(goal=(20,1,0))))
        self.assertTrue(car.at_destination(api, dict(goal=(5,1,0))))
        api.getbotvehicle.return_value = dict(vehicle_id=17,seat_id=0)
        car.exit(actions,api)
        api.setbotvehicle.assert_not_called()
        api.getbotvehicle.return_value = dict(vehicle_id=31,seat_id=0)
        car.exit(actions,api)
        car.exit(actions,api)
        api.setbotvehicle.assert_called_once_with(0)

    def test_worker_spawn_to_first_drive(self):
        self.replay_opening(missing_close=False)

    def test_worker_drives_recording_without_race_checkpoints(self):
        self.replay_opening(missing_close=False, road_markers=False)

    def test_worker_walks_to_marker_and_waits_for_automatic_shop_entry(self):
        for order in ("task_first", "position_first", "missed", "saved"):
            with self.subTest(order=order):
                self.replay_opening(missing_close=False, road_markers=False, visit=order)

    def test_worker_video_from_parking_through_both_calls_and_medkit(self):
        self.replay_opening(missing_close=False, road_markers=False, visit="video")

    def test_worker_restarts_medkit_hold_after_movement(self):
        self.replay_opening(missing_close=False, road_markers=False, visit="interrupted")

    def test_native_shop_exit_and_direct_styling_task_without_seat_prompt(self):
        self.replay_opening(missing_close=False, road_markers=False, visit="direct")

    def test_worker_from_spawn_through_mine_to_tutorial_gift(self):
        self.replay_opening(missing_close=False, road_markers=False, visit="direct", through_gift=True)

    def test_worker_closes_both_kiosk_and_car_guides_reliably(self):
        self.replay_opening(missing_close=False, car_guide=True)

    def test_worker_kiosk_loses_pickup_and_never_echoes_close(self):
        self.replay_opening(missing_close=True)

    def test_worker_kiosk_guide_and_pickup_removal_without_menu(self):
        self.replay_opening(missing_close=True, client_only=True)

    def test_worker_confirmed_kiosk_delivery_without_menu(self):
        self.replay_opening(missing_close=True, client_only=True, acknowledged=True)

    def replay_opening(self, *, missing_close, client_only=False, acknowledged=False, car_guide=False,
                       road_markers=True, visit=None, through_gift=False):
        events, callbacks, presses = [], {}, []
        video = visit in ("video", "interrupted", "direct")
        extra_wait = 4 if visit == "interrupted" else 1.8 if video else 0
        door = (2310.35, -1911.83, 22.01) if visit == "position_first" else (2310.50, -1911.68, 22.01)
        parking = (2307.18, -1918.46, 21.0)
        parked_at = door_shown = door_removed = None
        phone = dict(o=1, h="Дядя Слава", b="Ответить", t=2,
                     s="Нажмите 'Ответить' для ответа на звонок дяди Славы.")
        driver_times, medkit_times, inventory_times = [], [], []
        def register(event, **kw):
            def bind(fn):
                callbacks[fn.__name__] = fn
                return fn
            return bind
        api = Mock()
        api.INVENTORY_ITEM_ACTIONS = {18: "delete_item", 19: "use_item"}
        diagnostics = rakbot.TutorialTransportDiagnostics()
        api.session.players.bot.frozen = False
        api.session.connected = True
        api.session.sync.enabled = True
        reports = []
        def report_position():
            reports.append((api.getbotinterior(), api.getbotposition()))
        api.session.sync.send_player_sync.side_effect = report_position
        api.getbotposition.return_value = ROUTES[3].spawn
        api.getbotsyncstate.return_value = "onfoot"
        api.getbottargetposition.return_value = api.GetDialog.return_value = None
        api.getallpickups.return_value = api.getallvehicles.return_value = {}
        api.getall3dtextlabels.return_value = {4:dict(text="Дядя Слава",attached_player_id=65535,
            attached_vehicle_id=65535, x=START[0],y=START[1],z=START[2])}
        for method in ("getbotid","getbotinterior","getbothealth","getbotarmour","getbotmoney","getbotskin"):
            getattr(api, method).return_value = 0
        class End(BaseException):
            pass
        def quest(index):
            if missing_close and index == 1:
                x, y, z = PATH[-1]
                api.getallpickups.return_value = {2049: dict(x=x, y=y, z=z, model_id=19132, spawn_type=23)}
            events.append(MILESTONES[index]["id"])
            callbacks["on_quest"](api,MILESTONES[index]["task"])
        def spawn():
            callbacks["on_spawn"](api)
            quest(0)
            return True
        interactions_at_exit = []
        def move(*pos, **kwargs):
            nonlocal door_removed
            if video and events[-1] == "exit_shop":
                medkit_times.append(now[0])
            api.getbotposition.return_value = pos
            if kwargs["mode"] == "vehicle":
                api.sendchat.assert_called_once_with("/e")
                if events[-1] in ("drive_style", "resumed"):
                    self.assertEqual(api.getbotvehicle(), dict(vehicle_id=17, seat_id=0))
                    self.assertEqual(api.getbotsyncstate(), "vehicle")
                    return 1
                if events[-1] == "drive_fuel":
                    events.append("on_road_to_fuel")
                    if through_gift:
                        return 1
                    raise End()
                if events[-1] != "driving":
                    events.append("driving")
                    if video:
                        callbacks["on_ui"](api, 39, {"c": 1})
                        callbacks["on_ui"](api, 65, phone)
                        callbacks["on_map_icon"](api, 0, parking, 85, 0)
                if not visit:
                    raise End()
            elif video and events[-1] == "exit" and pos == (2308.83, -1911.50, 22.01):
                door_removed = now[0]
                callbacks["on_notification"](api, "Прогресс сохранен", None, False)
                callbacks["on_map_icon_off"](api, 0)
            return 1
        def interact(key):
            if events[-1] == "kiosk":
                presses.append((key, now[0]))
                if missing_close:
                    if key == 2049:
                        return
                    api.getallpickups.return_value = {}
                    if api.session.send_json.called:
                        if client_only:
                            return
                        events.append("menu")
                        callbacks["on_ui"](api,3,dict(o=1,items=FOOD))
                        return
                callbacks["on_ui"](api,87,dict(o=1,id=23,page=1))
            elif events[-1] == "parking":
                api.GetDialog.return_value = PARK
            else:
                callbacks["on_npc"](api,"Дядя Слава | Обучение",events[-1],0,[dict(key=9,text="Хорошо")])
        def npc(key):
            quest(1 if events[-1] == "approach" else 3)
        def choose_car(**kw):
            api.GetDialog.return_value = None
            if video:
                callbacks["on_ui"](api, 87, {"o": 1, "id": 21})
            quest(4)
            if car_guide:
                callbacks["on_ui"](api, 87, {"o": 1, "id": 29})
            car = dict(vehicle_id=17,model_id=1,x=PARKING[0]+2,y=PARKING[1],z=PARKING[2])
            api.getallvehicles.return_value = {17:car}
            api.getvehicle.return_value = car
            callbacks["on_checkpoint"](api,car["x"],car["y"],car["z"],2)
            return True
        def board(key, seat_id=0):
            if key == 0:
                events.append("exit")
                api.getbotvehicle.return_value = dict(vehicle_id=0, seat_id=0)
                api.getallvehicles.return_value = {}
                api.getvehicle.return_value = None
                api.getbotsyncstate.return_value = "onfoot"
                interactions_at_exit.append(api.pickup_interact.call_count)
                if not video and visit != "position_first":
                    callbacks["on_map_icon"](api, 0, door, 85, 0)
                # An unrelated pickup next to the marker must not change the walk.
                api.getallpickups.return_value = {
                    72: dict(x=2311.02, y=-1911.65, z=22.01, model_id=1, spawn_type=1)}
                return True
            api.getbotsyncstate.return_value = "vehicle"
            api.getbotvehicle.return_value = dict(vehicle_id=key, seat_id=seat_id)
            if video:
                if events[-1] in ("second_call", "drive_style"):
                    self.assertEqual(key, 17)
                    events.append("reboard")
                    api.getbotsyncstate.return_value = "onfoot"
                    return True
                driver_times.append(now[0])
                callbacks["on_quest"](api, "Заведите двигатель автомобиля")
                callbacks["on_ui"](api, 13, dict(o=1, i="Двигатель автомобиля выключен.", t=5, k=">>", s=3, b=2))
            else:
                quest(5)
            if road_markers:
                callbacks["on_race_checkpoint"](api,0,(2752,-2420,21),(2755,-2418,21),2)
            return True
        arrived_at = scans_at_door = None
        def counter(key):
            if key == 93:
                events.append("exit_pickup")
                return
            events.append("counter")
            api.GetDialog.return_value = dict(dialog_id=0, dialog_style=4, dialog_title="{0099FF}Магазин 24/7",
                dialog_button1="Купить", dialog_button2="",
                dialog_info="{FFF000}1. Фейерверки\t{00CC00}50000 руб\n2. Аптечка\t{00CC00}300 руб")
            api.SendDialogResponse.side_effect = buy
        def buy(**kw):
            events.append("purchase")
            callbacks["on_ui"](api, 39, {"c": 1})
            callbacks["on_ui"](api, 87, {"o": 1, "id": 22})
            return True
        def inventory():
            inventory_times.append(now[0])
            api.getbothealth.return_value = 50
            items = [58, 1, 0, 0, 0, 22, 1, 1, 0, 0]
            callbacks["on_inventory"](api, items, 0)
            callbacks["on_ui"](api, 33, dict(o=1, i=0, it=items))
            return True
        def video_step():
            nonlocal parked_at, door_shown
            if events[-1] == "enter_first" and api.sendchat.called:
                driver_times.append(now[0])
                quest(5)
            elif events[-1] == "driving" and api.getbotposition() == (2306.03, -1918.74, 21.03):
                if parked_at is None:
                    parked_at = now[0]
                if door_shown is None and now[0] - parked_at >= 1.5:
                    if visit == "direct":
                        callbacks["on_quest"](api, "Войдите в магазин 24/7")
                    callbacks["on_map_icon_off"](api, 0)
                    callbacks["on_map_icon"](api, 0, door, 85, 0)
                    door_shown = now[0]
            elif events[-1] == "exit" and api.getbotposition() == door:
                self.assertIsNotNone(door_removed)
                if now[0] - door_removed < 2.003:
                    return
                api.getbotposition.return_value = (1545.65, 416.499, 1001.039)
                callbacks["on_position"](api, *api.getbotposition())
                api.getbotinterior.return_value = 1
                callbacks["on_interior"](api, 1)
                quest(6)
                api.getallpickups.return_value = {
                    93: dict(x=1544.05, y=416.30, z=1001.04, model_id=19132, spawn_type=23),
                    94: dict(x=1547.13, y=414.24, z=1001.04, model_id=1314, spawn_type=23)}
            elif events[-1] == "purchase" and api.session.send_json.call_count == 3:
                quest(7)
                callbacks["on_ui"](api, 87, {"c": 1})
            elif events[-1] == "medkit_use" and api.session.send_json.call_args.args[0] == 33:
                medkit_times.append(now[0])
                callbacks["on_ui"](api, 33, {"t": 19} if visit == "direct" else {"c": 1})
                api.getbothealth.return_value = 100
                quest(8)
                callbacks["on_ui"](api, 13, dict(o=1, t=3,
                    i="Вы использовали аптечку. Здоровье пополнено на 60 единиц."))
            elif events[-1] == "medkit_use" and visit == "interrupted" and inventory_times:
                elapsed = now[0] - inventory_times[0]
                api.getbottargetposition.return_value = api.getbotposition() if 1 <= elapsed < 2 else None
            elif events[-1] == "exit_pickup":
                events.append("outside")
                api.getbotposition.return_value = (2307.36, -1912.12, 21.85)
                api.getbotinterior.return_value = 0
                callbacks["on_interior"](api, 0)
                callbacks["on_position"](api, *api.getbotposition())
                callbacks["on_ui"](api, 39, {"c": 1})
                callbacks["on_ui"](api, 65, phone)
            elif events[-1] == "outside" and api.send_call_notification_response.call_count == 2:
                events.append("second_call")
                if visit == "direct":
                    quest(9)
                else:
                    callbacks["on_quest"](api, "Сесть в автомобиль")
                car = dict(vehicle_id=17, model_id=1, x=2307.61, y=-1917.15, z=21.85)
                api.getallvehicles.return_value = {17: car}
                api.getvehicle.return_value = car
                # The original car returns to the stream without a map icon.
            elif events[-1] == "reboard":
                # The server may advance the task before driver sync switches locally.
                if visit == "direct":
                    events.append("resumed")
                else:
                    quest(9)
            elif events[-1] in ("drive_style", "resumed"):
                if visit == "direct" and events[-1] == "drive_style":
                    return
                if api.getbotsyncstate() == "onfoot":
                    self.assertEqual(api.getbotposition(), (2307.61, -1917.15, 21.85))
                    api.getbotsyncstate.return_value = "vehicle"
                elif api.getbotposition() == tuple(routes()["drive_style.vehicle"]["points"][-1]):
                    events.append("garage")
                    callbacks["on_ui"](api, 13, {"o":1, "t":3, "b":0, "s":-1, "i":"Прогресс сохранён"})
            elif events[-1] == "garage" and api.session.send_json.call_args.args[0] == 13:
                events.append("palette")
                callbacks["on_ui"](api, 28, {"o":1, "m":200, "s":712})
                api.getbotinterior.return_value = 1
                callbacks["on_interior"](api, 1)
            elif events[-1] == "palette" and api.session.send_json.call_args.args[0] == 28:
                events.append("paint")
                callbacks["on_ui"](api, 28, {"c":1})
                callbacks["on_ui"](api, 65, dict(o=1, h="Дядя Слава", b="Ответить", t=2))
            elif events[-1] == "paint":
                self.assertEqual(api.send_call_notification_response.call_count, 2)
                api.getbotinterior.return_value = 0
                callbacks["on_interior"](api, 0)
                api.getbotposition.return_value = tuple(routes()["drive_fuel.vehicle"]["points"][0])
                events.append("outside_garage")
            elif events[-1] == "outside_garage" and api.send_call_notification_response.call_count == 3:
                events.append("third_call")
                callbacks["on_ui"](api, 114, {"o":1, "t":"Дядя Слава: Алло! Блин, я же совсем забыл!", "d":2})
            elif events[-1] == "third_call" and api.session.send_json.call_args.args[0] == 114:
                replies = sum(c.args[0] == 114 for c in api.session.send_json.call_args_list)
                if replies == 3:
                    quest(10)
                elif replies in (1, 2):
                    text = ("Там в «Ласточке» бензина – что воробей напрыскал.",
                            "Срочно езжай на заправку, а то встанешь посередине дороги!")[replies - 1]
                    callbacks["on_ui"](api, 114, {"o":1, "t":"Дядя Слава: " + text, "d":2})
        if video:
            api.open_inventory.side_effect = inventory
            api.SendPickup.side_effect = counter
        api.connect.side_effect = spawn
        api.MoveToCoord.side_effect = move
        api.pickup_interact.side_effect = interact
        api.send_npc_dialog_response.side_effect = npc
        api.SendDialogResponse.side_effect = choose_car
        api.setbotvehicle.side_effect = board
        now = [100.]
        late = late_error = None
        finished = False
        def sleep(delay):
            nonlocal arrived_at, scans_at_door, late, late_error, finished
            now[0] += 0.25
            if through_gift and events[-1] == "on_road_to_fuel":
                if late is None:
                    from slava_journey import continue_to_gift
                    late = continue_to_gift(self, api, callbacks)
                try:
                    next(late)
                except StopIteration:
                    finished = True
                    raise End()
                except Exception as exc:
                    # The production worker reports ordinary exceptions as a status.
                    late_error = exc
                    raise End()
                return
            if video:
                video_step()
            if acknowledged and api.session.send_json.called:
                for name in ("kiosk_interact_2049", "kiosk_interact_18", "kiosk_guide_87"):
                    diagnostics.mark(name, "ack_at")
            if not missing_close and api.session.send_json.called and not api.setbotfood.called:
                events.append("menu")
                callbacks["on_ui"](api,87,dict(c=1))
                callbacks["on_ui"](api,3,dict(o=1,items=FOOD))
            if client_only and api.setbotfood.called and events[-1] == "kiosk":
                self.assertGreaterEqual(now[0] - presses[-1][1], 4)
                events.append("order")
                quest(2)
            if api.setbotfood.called and events[-1]=="menu":
                quest(2)
            if visit and not video and events[-1] == "exit" and api.getbotposition() == door:
                events.append("door")
                arrived_at = now[0]
                scans_at_door = api.getallpickups.call_count
                if visit == "task_first":
                    quest(6)
                elif visit == "saved":
                    callbacks["on_notification"](api, "Прогресс сохранён", None, False)
            if arrived_at is not None and "inside" not in events and now[0] - arrived_at >= 12:
                api.sendchat.assert_called_once_with("/e")
                self.assertEqual(api.getbotposition(), door)
                self.assertEqual(api.getallpickups.call_count, scans_at_door)
                self.assertEqual(api.pickup_interact.call_count, interactions_at_exit[0])
                visits = [move for move in api.MoveToCoord.call_args_list if move.args == door]
                self.assertEqual(len(visits), 2 if visit == "missed" else 1)
                if visit in ("missed", "saved"):
                    quest(6)
                api.getbotposition.return_value = (1545.65, 416.5, 1001.04)
                api.getbotinterior.return_value = 3
                api.getall3dtextlabels.return_value = {17: dict(text="Список товаров Введите /buy",
                    attached_player_id=65535, attached_vehicle_id=65535, x=1547.58,y=415.02,z=1001.04)}
                events.append("inside")
            if arrived_at is not None and visit == "position_first" and now[0] - arrived_at >= 13 and "medkit_buy" not in events:
                api.sendchat.assert_called_once_with("/e")
                quest(6)
            if visit and api.sendchat.call_count > 1:
                events.append("counter")
                raise End()
            if now[0] > (200 if video else 195 if visit else 135) + extra_wait:
                raise End()
        class Offline:
            def __init__(self,*args,**kwargs):
                self.api = api
                self.session = api.session
                self.session.is_reconnecting.return_value = False
                self.session.registration.status.return_value = {"state":"authenticated"}
            def close(self):
                pass
        delivery = {"interface_sync": (3, 2, 0)}
        modules = {"bot":NS(Bot=Offline),"core":NS(logger=Mock()),"logic.json_ui":NS(JsonUIConfig=Mock()),
            "logic.registration":NS(RegistrationConfig=Mock()),"logic.events":NS(emitter=NS(on=register)),
            "samp.constants":NS(PacketReliability=NS(RELIABLE=2, RELIABLE_ORDERED=3)),
            "samp.sender":NS(PACKET_DELIVERY=delivery),
            "samp.interfaces":NS(InterfaceID=IDS,build_json_packet=Mock()),
            "samp.packets":NS(PacketBuilder=Mock()),"samp.parsers":NS(RPC_PARSERS={}),
            "samp.sync":NS(PlayerSyncScheduler=Mock())}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, modules), \
                patch.object(rakbot, "TutorialTransportDiagnostics", return_value=diagnostics), \
                patch.object(rakbot.signal,"signal"), patch.object(sys,"path",list(sys.path)), \
                patch.dict(os.environ, {}, clear=True), patch("time.sleep",sleep), \
                patch("time.monotonic",lambda:now[0]):
            profile = Path(tmp)/"account.json"
            profile.write_text(json.dumps(dict(password="example", nick="test", ip="127.0.0.1", port=1)))
            try:
                rakbot.worker(profile, "existing", tutorial=True, levelup=True)
            except End:
                pass
            details = json.loads((Path(tmp)/"status.json").read_text())
            if through_gift:
                if late_error:
                    raise AssertionError((details["story_action_status"], details["tutorial_trace"][-5:])) from late_error
                self.assertTrue(finished, str((events, details.get("failure"), details["tutorial_trace"][-5:])))
                self.assertEqual(details["story_progress"]["stage_id"], "gift")
                self.assertFalse(details["story_progress"]["blocked"])
                self.assertEqual(details["story_gift"], dict(stage="notified", rubles=20000, level=2, xp=8))
                self.assertEqual(details["story_receipts"], dict(recommended_octane=95, fuel_cost=0,
                    fuel_liters=107, mine_range=[50, 100, 100], ore_delivered_kg=17,
                    shift_ore_kg=17, shift_rubles=250))
                return
            expected = ["approach","kiosk","order" if client_only else "menu","return_first","parking","enter_first",
                        "drive_shop","driving"]
            if video:
                self.assertIsNotNone(door_shown, "Вышел из машины до смены метки парковки на дверь")
                self.assertIsNotNone(door_removed)
                expected.extend(["exit", "medkit_buy", "counter", "purchase", "medkit_use", "exit_shop",
                                 "exit_pickup", "outside", "second_call"])
                expected.extend(["drive_style", "reboard", "resumed"] if visit == "direct" else ["reboard", "drive_style"])
                expected.extend(["garage", "palette", "paint", "outside_garage", "third_call", "drive_fuel", "on_road_to_fuel"])
                self.assertEqual(events, expected, str((details["story_action_status"], details["tutorial_trace"])))
                self.assertGreaterEqual(driver_times[1] - driver_times[0], 4.53)
                api.sendchat.assert_called_once_with("/e")
                api.send_notification_response.assert_called_once_with(c=13, notification_type=1, notification_s=3, button=2)
                self.assertEqual(api.send_call_notification_response.call_args_list,
                                 [call(notification_type=2, button=1)] * 3)
                self.assertEqual(api.setbotvehicle.call_args_list, [call(17, seat_id=0), call(0), call(17, seat_id=0)])
                inventory_requests = [call(33, {"ga": 22, "os": 1, "s": 1, "t": 19}, packet_name="interface_medkit_use")]
                if visit == "direct":
                    inventory_requests.append(call(33, {"t": 16}, packet_name="interface_inventory_close"))
                self.assertEqual(api.session.send_json.call_args_list,
                    [call(87, {"c": 1}, packet_name=GUIDE_CLOSE_PACKET)] * 3 + inventory_requests + [
                    call(13, {"b": 0, "s": -1, "t": 1}, packet_name="interface_notification_response"),
                    call(28, {"d": "FF000000", "t": 1, "m": 0}, packet_name="interface_tutorial_paint"),
                    ] + [call(114, {"c": 1}, packet_name="interface_npc_dialog_response")] * 3)
                self.assertEqual(api.SendPickup.call_args_list, [call(94), call(93)])
                self.assertEqual(reports[-4:], [(0, door), (1, (1545.65, 416.499, 1001.039)),
                                                 (1, (1547.72, 414.56, 1001.04)),
                                                 (1, (1544.19, 416.25, 1001.04))])
                self.assertEqual(api.pickup_interact.call_count, interactions_at_exit[0])
                self.assertEqual(api.SendDialogResponse.call_args_list, [call(r=1,l=0), call(r=1,l=1)])
                api.open_inventory.assert_called_once_with()
                api.send_json.assert_not_called()
                api.inventory_action.assert_not_called()
                trace = details["tutorial_trace"]
                hold = next(i for i, line in enumerate(trace) if "удерживаю слот 1" in line)
                use = next(i for i, line in enumerate(trace) if "Использование · аптечка" in line)
                self.assertLess(hold, use)
                self.assertEqual(sum("удерживаю слот 1" in line for line in trace),
                                 2 if visit == "interrupted" else 1)
                self.assertGreaterEqual(medkit_times[0] - inventory_times[0], extra_wait)
                self.assertGreaterEqual(medkit_times[1] - medkit_times[0], 6)
                self.assertIn("HP 50 → 100", details["story_medkit"])
                self.assertIn("игра подтвердила", details["story_medkit"])
                return
            if visit:
                expected.extend(["exit", "door"])
                expected.extend(["inside", "medkit_buy"] if visit == "position_first" else ["medkit_buy", "inside"])
                expected.append("counter")
            self.assertEqual(events, expected, str((details["story_action_status"], details["failure"],
                                                   details["tutorial_trace"])))
            if visit:
                api.SendPickup.assert_not_called()
                self.assertEqual(reports.count((0, door)), 2 if visit == "missed" else 1)
                self.assertEqual(api.pickup_interact.call_count, interactions_at_exit[0])
                self.assertEqual(api.sendchat.call_args_list, [call("/e"), call("/buy")])
                self.assertEqual(api.getbotposition(), (1547.72, 414.56, 1001.04))
                self.assertTrue(details["story_shop"]["inside"])
                return
        self.assertEqual(details["kiosk_version"], 4)
        if acknowledged:
            self.assertEqual([k for k,_ in presses], [2049,18])
        elif missing_close:
            self.assertEqual([k for k,_ in presses], [2049,18,18])
            self.assertGreaterEqual(presses[2][1] - presses[1][1], 3)
            self.assertNotIn("закрытие подтверждено", str(details["previous_kiosk"]))
        close = call(87, {"c": 1}, packet_name=GUIDE_CLOSE_PACKET)
        self.assertEqual(api.session.send_json.call_args_list, [close, close] if car_guide else [close])
        api.close_interface.assert_not_called()
        self.assertEqual(delivery["interface_sync"], (3, 2, 0))
        self.assertEqual(delivery[GUIDE_CLOSE_PACKET], (2, 2, 0))
        api.setbotfood.assert_called_once_with(8 if client_only else 42)
        api.setbotvehicle.assert_called_once_with(17,seat_id=0)
        self.assertIn(PATH[-1],[call.args for call in api.MoveToCoord.call_args_list])
        if road_markers:
            self.assertEqual(api.MoveToCoord.call_args.args, (2752, -2420, 21))
        else:
            self.assertIn(list(api.MoveToCoord.call_args.args), routes()["drive_shop.vehicle"]["points"])
        self.assertEqual(api.send_npc_dialog_response.call_count,2)
        api.sendchat.assert_called_once_with("/e")
