"""Replay PyRakBR events through the actual Bbot worker, without a socket."""

import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, call, patch

import rakbot
from story_kiosk import COUNTER_ROTATION, GUIDE_CLOSE_PACKET, PATH
from story_paths import POINTS
from story_progress import GIFT
from tutorial import APPROACH_TASK, KIOSK_TASK, RETURN_TASK

IDS = NS(
    AUTH=38,
    PASSWORD=50,
    SPAWN_SELECT=50,
    NOTIFICATION=13,
    DIALOG_MENU=10,
    NPC_DIALOG=63,
    DIALOG_NPC=114,
    SHOP_FOOD=3,
    CASES=73,
    INVENTORY=33,
    CINEMATIC=76,
    REWARD=74,
    QUEST_TASK=39,
    CALL_NOTIFICATION=65,
)
FOOD = [dict(name="Чай", id=32, price=5), dict(name="Сосиска в тесте", id=42, price=580)]
PARK = dict(
    dialog_id=7,
    dialog_style=5,
    dialog_title="Вызов транспорта",
    dialog_info="номер\tназвание\tстоимость\n1.\tЛасточка дяди Славы\tБесплатно",
    dialog_button1="Выбрать",
    dialog_button2="",
)
NPC = POINTS["intro"][-1]


class ReplayFinished(BaseException):
    """Leave the event loop without letting the worker swallow an assertion."""


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.callbacks = {}
        self.diagnostics = rakbot.TutorialTransportDiagnostics()
        self.delivery = {"interface_sync": (3, 2, 0)}
        self.now = 100.0
        self.api = api = Mock()
        api.session.players.bot.frozen = False
        api.session.connected = api.session.sync.enabled = True
        api.session.registration.status.return_value = {"state": "authenticated"}
        api.session.is_reconnecting.return_value = False
        api.session.send_json.return_value = True
        api.is_connected.return_value = True
        api.getbotposition.return_value = POINTS["intro"][0]
        api.getbotsyncstate.return_value = "onfoot"
        api.getbottargetposition.return_value = api.GetDialog.return_value = None
        api.getallpickups.return_value = api.getallvehicles.return_value = {}
        api.getall3dtextlabels.return_value = {
            4: dict(
                text="Дядя Слава",
                attached_player_id=65535,
                attached_vehicle_id=65535,
                x=NPC[0],
                y=NPC[1],
                z=NPC[2],
            )
        }
        for method in ("getbotid", "getbotinterior", "getbothealth", "getbotarmour", "getbotmoney", "getbotskin"):
            getattr(api, method).return_value = 0

        def move(*point, **options):
            api.getbotposition.return_value = point
            return api.MoveToCoord.call_count

        api.MoveToCoord.side_effect = move
        api.connect.side_effect = self.spawn
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.profile = Path(folder.name) / "account.json"
        self.profile.write_text(json.dumps(dict(password="example", nick="test", ip="127.0.0.1", port=1)))
        self.pending = self.profile.with_name("kiosk_order.pending")

    def details(self):
        return json.loads(self.profile.with_name("status.json").read_text())

    def emit(self, event, *args):
        self.callbacks[event](self.api, *args)

    def ui(self, interface, **data):
        self.emit("on_ui", interface, data)

    def quest(self, task, point=None):
        self.emit("on_quest", task)
        if point:
            self.emit("on_map_icon", 0, point, 85, 0)

    def spawn(self):
        self.emit("on_spawn")
        self.emit("on_position", *self.api.getbotposition())
        return True

    def until(self, condition, seconds=20):
        deadline = self.now + seconds
        while not condition():
            if self.now > deadline:
                report = self.details()
                self.fail((report["tutorial"], report["story_action_status"], report["tutorial_trace"][-8:]))
            yield

    def replay(self, script, *, mode="existing", tutorial=True, levelup=True, test=False, disconnected=False):
        api = self.api

        class OfflineBot:
            def __init__(self, *args, **kwargs):
                self.api, self.session = api, api.session

            def close(self):
                pass

        def register(event, **kw):
            def bind(fn):
                self.callbacks[fn.__name__] = fn
                return fn

            return bind

        def advance(delay):
            self.now += delay
            try:
                next(script)
            except (StopIteration, AssertionError) as exc:
                raise ReplayFinished from exc

        modules = {
            "bot": NS(Bot=OfflineBot),
            "core": NS(logger=Mock()),
            "logic.json_ui": NS(JsonUIConfig=Mock()),
            "logic.registration": NS(RegistrationConfig=Mock()),
            "logic.events": NS(emitter=NS(on=register)),
            "samp.constants": NS(PacketReliability=NS(RELIABLE=2)),
            "samp.sender": NS(PACKET_DELIVERY=self.delivery),
            "samp.interfaces": NS(InterfaceID=IDS, build_json_packet=Mock()),
            "samp.packets": NS(PacketBuilder=Mock()),
            "samp.parsers": NS(RPC_PARSERS={}),
            "samp.sync": NS(PlayerSyncScheduler=Mock()),
        }
        env = {"BOT_TUTORIAL_TEST_ENDPOINT": "127.0.0.1:1"} if test else {}
        with (
            patch.dict(sys.modules, modules),
            patch.object(sys, "path", list(sys.path)),
            patch.object(rakbot, "TutorialTransportDiagnostics", return_value=self.diagnostics),
            patch.object(rakbot.signal, "signal"),
            patch.dict(os.environ, env, clear=True),
            patch("time.sleep", advance),
            patch("time.monotonic", lambda: self.now),
        ):
            try:
                result = rakbot.worker(self.profile, mode, tutorial=tutorial, levelup=levelup, tutorial_test=test)
            except ReplayFinished as done:
                if isinstance(done.__cause__, AssertionError):
                    raise done.__cause__
                self.assertFalse(disconnected, "the story worker must stop on disconnect")
            else:
                self.assertTrue(disconnected, self.details()["failure"])
                self.assertEqual(result, 1)
                self.assertEqual(self.details()["state"], "closed")

    def npc(self, text):
        self.emit("on_npc", "Дядя Слава | Обучение", text, 0, [dict(key=9, text="Хорошо")])

    def kiosk(self):
        x, y, z = PATH[-1]
        self.api.getallpickups.return_value = {2049: dict(x=x, y=y, z=z, model_id=19132, spawn_type=23)}
        self.quest(KIOSK_TASK, PATH[-1])

    def opening(self, *, missed_close=False, client_only=False, acknowledged=False, car_hint=False):
        api = self.api
        self.quest(APPROACH_TASK, NPC)
        yield from self.until(lambda: api.pickup_interact.called)
        api.pickup_interact.assert_called_once_with(18)
        self.assertEqual(api.getbotposition(), NPC)
        self.npc("Привет")
        yield from self.until(lambda: api.send_npc_dialog_response.called)
        intro_moves = api.MoveToCoord.call_count
        self.kiosk()
        self.ui(39, c=1)
        yield from self.until(lambda: api.pickup_interact.call_count == 3)
        self.assertEqual(api.pickup_interact.call_args_list[1:], [call(2049), call(18)])
        kiosk_moves = api.MoveToCoord.call_args_list[intro_moves:]
        self.assertEqual([move.args for move in kiosk_moves], list(PATH))
        self.assertTrue(
            all(m.kwargs["randomization"] == 0 and m.kwargs["coord_delay"] == 0.82 for m in kiosk_moves)
        )
        api.setbotrotation.assert_called_once_with(COUNTER_ROTATION)
        api.getallpickups.return_value = {}
        self.ui(87, o=1, id=23, page=1)
        yield from self.until(lambda: api.session.send_json.called)
        api.session.send_json.assert_called_once_with(87, {"c": 1}, packet_name=GUIDE_CLOSE_PACKET)
        self.assertEqual(self.delivery["interface_sync"], (3, 2, 0))
        self.assertEqual(self.delivery[GUIDE_CLOSE_PACKET], (2, 2, 0))
        if acknowledged:
            for name in ("kiosk_interact_2049", "kiosk_interact_18", "kiosk_guide_87"):
                self.diagnostics.mark(name, "ack_at")
        elif missed_close:
            sent = self.now
            yield from self.until(lambda: api.pickup_interact.call_count == 4)
            api.pickup_interact.assert_called_with(18)
            self.assertGreaterEqual(self.now - sent, 2.9)
        else:
            self.ui(87, c=1)
        if not client_only:
            self.ui(3, o=1, items=FOOD)
        yield from self.until(lambda: api.setbotfood.called)
        self.assertTrue(self.pending.is_file())
        self.ui(3, o=1, items=FOOD)
        yield
        api.setbotfood.assert_called_once_with(8 if client_only else 42)
        self.assertEqual(api.MoveToCoord.call_count, intro_moves + len(PATH))
        self.assertEqual(api.pickup_interact.call_count, 4 if missed_close and not acknowledged else 3)
        self.quest(RETURN_TASK, NPC)
        self.assertFalse(self.pending.exists())
        presses = api.pickup_interact.call_count
        yield from self.until(lambda: api.pickup_interact.call_count > presses)
        self.assertEqual(api.getbotposition(), NPC)
        self.npc("Вернулся?")
        yield from self.until(lambda: api.send_npc_dialog_response.call_count == 2)
        self.quest("Подойти к парковке автомобилей", POINTS["parking"][-1])
        yield from self.until(lambda: api.pickup_interact.call_count > presses + 1)
        self.assertEqual(api.getbotposition(), POINTS["parking"][-1])
        api.GetDialog.return_value = PARK
        yield from self.until(lambda: api.SendDialogResponse.called)
        api.SendDialogResponse.assert_called_once_with(r=1, l=0)
        x, y, z = POINTS["first_shop"][0]
        api.getallvehicles.return_value = {17: dict(vehicle_id=17, x=x, y=y, z=z)}
        self.quest("Сесть в «Ласточку» дяди Славы")
        if car_hint:
            self.ui(87, o=1, id=21)
            yield from self.until(lambda: api.session.send_json.call_count == 2)
            api.session.send_json.assert_called_with(87, {"c": 1}, packet_name="interface_vehicle_hint_close")
            self.ui(87, c=1)
        yield from self.until(lambda: api.setbotvehicle.called)
        api.setbotvehicle.assert_called_once_with(17, seat_id=0)
        self.quest("Завести двигатель")
        yield
        api.sendchat.assert_not_called()
        api.getbotsyncstate.return_value = "vehicle"
        api.getbotposition.return_value = POINTS["first_shop"][0]
        yield from self.until(lambda: api.sendchat.called)
        self.quest("Завести двигатель")
        yield
        api.sendchat.assert_called_once_with("/e")
        self.quest("Отправиться в магазин «24/7»")
        yield from self.until(lambda: api.getbotposition() == POINTS["first_shop"][1])
        self.assertEqual(api.MoveToCoord.call_args.kwargs["mode"], "vehicle")
        self.assertEqual(self.details()["kiosk_version"], 4)
        api.close_interface.assert_not_called()
        api.SendPickup.assert_not_called()

    def test_levelup_from_intro_to_first_drive(self):
        self.replay(self.opening(car_hint=True))

    def test_kiosk_recovery_after_pickup_disappears(self):
        self.replay(self.opening(missed_close=True))

    def test_kiosk_client_menu_without_echo(self):
        self.replay(self.opening(missed_close=True, client_only=True))

    def test_kiosk_client_menu_with_acknowledged_delivery(self):
        self.replay(self.opening(missed_close=True, client_only=True, acknowledged=True))

    def test_dedicated_test_also_uses_bbot_kiosk(self):
        self.replay(self.opening(), mode="auto", levelup=False, test=True)
        self.assertTrue(self.details()["test_timeline"])
        self.assertNotIn("example", str(self.details()["test_timeline"]))

    def test_story_off_has_no_controller_actions(self):
        def events():
            self.quest(APPROACH_TASK, NPC)
            self.npc("Привет")
            yield
            self.kiosk()
            self.ui(87, o=1, id=23)
            self.ui(3, o=1, items=FOOD)
            yield
            yield

        self.replay(events(), tutorial=False)
        for method in ("setbotfood", "send_npc_dialog_response", "sendchat", "pickup_interact", "MoveToCoord"):
            getattr(self.api, method).assert_not_called()

    def test_gift_requires_distinct_server_events(self):
        def events():
            self.quest(GIFT)
            yield
            self.assertEqual(self.details()["tutorial_gift"], {"stage": "prompt"})
            self.emit("on_story_cases", [1])
            self.emit("on_story_prizes", [7])
            yield
            self.assertEqual(self.details()["tutorial_gift"], {"stage": "preview"})
            self.ui(13, o=1, i="Награды получены в «Добычу»")
            self.ui(13, o=1, i="Вы получили 100 рублей")
            yield

        self.replay(events())
        self.assertEqual(self.details()["tutorial_gift"], {"stage": "notified", "rubles": 100})
        self.api.session.send_json.assert_not_called()

    def at(self, key, index=-1, seconds=40):
        yield from self.until(lambda: self.api.getbotposition() == POINTS[key][index], seconds)

    def position(self, point, sync="onfoot", interior=0):
        self.api.getbotposition.return_value = point
        self.api.getbotsyncstate.return_value = sync
        self.api.getbotinterior.return_value = interior
        self.emit("on_interior", interior)
        self.emit("on_position", *point)

    def dialog(self, title, body, yes="Да", no="Нет", style=0):
        fields = ("dialog_id", "dialog_style", "dialog_title", "dialog_info", "dialog_button1", "dialog_button2")
        args = (19, style, title, body, yes, no)
        self.api.GetDialog.return_value = dict(zip(fields, args))
        self.emit("on_dialog", *args)

    def wait_packet(self, iid, data):
        count = self.api.session.send_json.call_count
        yield from self.until(lambda: self.api.session.send_json.call_count > count)
        self.assertEqual(self.api.session.send_json.call_args.args, (iid, data))

    def phone(self):
        self.ui(65, o=1, h="Дядя Слава", b="Ответить", t=2)
        yield from self.wait_packet(65, {"t": 2, "b": 1})

    def listen(self, lines):
        for line in lines:
            self.ui(114, o=1, d=2, t=line)
            yield from self.wait_packet(114, {"c": 1})

    def first_shop(self):
        from story_route import CALL_GATE_INDEX
        from story_medkit import BUY, USE, EXIT, DOOR, LINES

        api = self.api
        yield from self.opening()
        yield from self.at("first_shop", CALL_GATE_INDEX)
        self.ui(39, c=1)
        yield from self.phone()
        self.emit("on_npc_line", 3, "Дядя Слава: Алло! Аккуратней там за рулем, чтоб ни царапины!", 1)
        yield from self.wait_packet(114, {"c": 1})
        moves = api.MoveToCoord.call_count
        yield
        self.assertEqual(api.MoveToCoord.call_count, moves)
        self.quest("Отправиться в магазин «24/7»")
        yield from self.at("first_shop")
        parked = self.now
        yield from self.until(lambda: api.setbotvehicle.call_count == 2)
        api.setbotvehicle.assert_called_with(0)
        self.assertGreaterEqual(self.now - parked, 2)
        self.position(POINTS["first_door"][0])
        yield from self.at("first_door")
        self.ui(13, o=1, t=3, b=0, s=-1, i="Прогресс сохранён")
        yield from self.wait_packet(13, {"b": 0, "s": -1, "t": 1})
        api.SendPickup.assert_not_called()
        self.quest(BUY)
        yield
        api.sendchat.assert_called_once_with("/e")
        self.position(POINTS["medkit"][0], interior=1)
        yield from self.until(lambda: api.sendchat.call_count == 2)
        api.sendchat.assert_called_with("/buy")
        self.dialog("Магазин 24/7", "1. Телефон\n2. Аптечка", "Купить", "", 2)
        yield from self.until(lambda: api.SendDialogResponse.call_count == 2)
        api.SendDialogResponse.assert_called_with(r=1, l=1)
        self.ui(87, o=1, id=22)
        yield from self.wait_packet(87, {"c": 1})
        self.quest(USE)
        yield from self.until(lambda: api.open_inventory.called)
        self.ui(33, o=1, i=0, it=[58, 1, 0, 0, 0, 22, 1, 7, 0, 0])
        yield from self.wait_packet(33, {"t": 19, "ga": 22, "s": 7, "os": 7})
        api.open_inventory.assert_called_once_with()
        self.quest(EXIT)
        api.getallpickups.return_value = {93: dict(x=DOOR[0], y=DOOR[1], z=DOOR[2], model_id=19132, spawn_type=23)}
        yield from self.wait_packet(33, {"t": 16})
        yield from self.until(lambda: api.SendPickup.called)
        api.SendPickup.assert_called_once_with(93)
        self.position(POINTS["first_return"][0])
        self.ui(39, c=1)
        yield from self.phone()
        yield from self.listen(LINES)
        x, y, z = POINTS["styling"][0]
        api.getallvehicles.return_value = {17: dict(vehicle_id=17, x=x, y=y, z=z)}
        self.ui(39, o=1, mq="Сесть в автомобиль")
        yield from self.until(lambda: api.setbotvehicle.call_count == 3)
        api.setbotvehicle.assert_called_with(17, seat_id=0)

    def garage(self):
        from story_styling import AFTER_PAINT_LINES, PAINT

        api = self.api
        yield from self.first_shop()
        self.quest("Отправиться в стайлинг-центр")
        yield
        self.assertEqual(api.setbotvehicle.call_count, 3)
        self.position(POINTS["styling"][0], "vehicle")
        yield from self.at("styling")
        self.ui(39, c=1)
        self.ui(13, o=1, t=3, b=0, s=-1, i="Прогресс сохранён")
        yield from self.wait_packet(13, {"b": 0, "s": -1, "t": 1})
        self.ui(28, o=1, m=200, s=712)
        self.position(POINTS["styling"][-1], "vehicle", 1)
        yield from self.wait_packet(28, PAINT)
        self.ui(28, c=1)
        self.position(POINTS["fuel"][0], "vehicle")
        yield from self.phone()
        yield from self.listen(AFTER_PAINT_LINES)
        self.quest("Ехать на заправку")
        self.ui(87, o=1, id=2)
        yield from self.wait_packet(87, {"c": 1})
        yield from self.at("fuel")
        api.setbotfood.assert_called_once_with(42)
        self.assertEqual(api.sendchat.call_args_list, [call("/e"), call("/buy")])

    def test_worker_handles_shop_inventory_and_styling_calls(self):
        self.replay(self.garage())

    def leave_car(self, next_path):
        requests = self.api.setbotvehicle.call_count
        yield from self.until(lambda: self.api.setbotvehicle.call_count > requests)
        self.api.setbotvehicle.assert_called_with(0)
        self.position(POINTS[next_path][0])

    def board_again(self, next_path):
        api = self.api
        x, y, z = POINTS[next_path][0]
        api.getallvehicles.return_value = {17: dict(vehicle_id=17, x=x, y=y, z=z)}
        requests = api.setbotvehicle.call_count
        self.quest("Сесть в автомобиль")
        yield from self.until(lambda: api.setbotvehicle.call_count > requests)
        api.setbotvehicle.assert_called_with(17, seat_id=0)
        self.position((x, y, z), "vehicle")

    def transfer(self, road, destination):
        yield from self.at(road)
        yield
        self.assertEqual(self.details()["tutorial"], "route_wait_transfer")
        self.ui(13, o=1, t=3, i="Хочешь пропустить поездку?", d=8, s=15, k="Да", b=1)
        yield
        self.api.send_notification_response.assert_called_with(notification_type=3, notification_s=15, button=1)
        self.ui(39, c=1)
        yield
        self.assertEqual(self.api.getbotposition(), POINTS[road][-1])
        # Only the game moves the vehicle across the missing road segment.
        self.position(POINTS[destination][0], "vehicle")
        yield

    def fuel_and_repair(self):
        api = self.api
        yield from self.garage()
        self.quest("Заправить автомобиль")
        self.ui(2, o=1, h="Рекомендуемый тип топлива: 95")
        yield
        self.assertEqual(self.details()["tutorial"], "fuel_wait_input")
        self.assertEqual(self.details()["tutorial_work"], {"recommended_octane": 95})
        self.emit("on_game_text", 1, 3, "Сумма: 0 rub Литров: 107")
        self.quest("Отъехать от заправки")
        yield from self.at("pull_out")
        self.quest("Купить канистру с бензином")
        yield from self.leave_car("canister")
        yield from self.at("canister")
        self.dialog("Покупка канистры", "Канистра на этой заправке стоит 500 руб\nВы хотите купить ее?")
        yield from self.until(lambda: api.SendDialogResponse.call_count == 3)
        api.SendDialogResponse.assert_called_with(r=1, i="")
        self.quest("Войти в магазин 24/7")
        yield from self.at("second_door")
        self.position(POINTS["repair"][0], interior=1)
        self.quest("Купить ремонтный набор")
        x, y, z = POINTS["repair"][1]
        api.getall3dtextlabels.return_value[5] = dict(
            text="Список товаров Введите /buy", x=x, y=y, z=z, attached_player_id=65535, attached_vehicle_id=65535
        )
        yield from self.until(lambda: api.sendchat.call_count == 3)
        api.sendchat.assert_called_with("/buy")
        self.dialog("Магазин 24/7", "Аптечка\t300 руб\nРемонтный набор\t790 руб", "Купить", "", 4)
        yield from self.until(lambda: api.SendDialogResponse.call_count == 4)
        api.SendDialogResponse.assert_called_with(r=1, l=1)
        self.quest("Выйти из магазина 24/7")
        self.ui(87, o=1, id=24)
        yield from self.wait_packet(87, {"c": 1})
        yield from self.at("second_exit")
        self.position(POINTS["second_return"][0])
        yield from self.board_again("arzamas")
        self.quest("Отправиться в Арзамас")
        yield from self.at("arzamas")
        self.quest("Отправиться к шахте")
        yield from self.transfer("mine_road", "mine_park")
        yield from self.at("mine_park")
        self.quest("Войти в шахту")
        yield from self.leave_car("mine_door")
        yield from self.at("mine_door")

    def mine_and_home(self):
        from story_progress import TOUR

        api = self.api
        yield from self.fuel_and_repair()
        self.position(POINTS["locker"][0], interior=1)
        self.ui(39, c=1)
        for key, (line, answer) in enumerate(TOUR, 10):
            self.emit("on_npc", "Прораб - Кириллыч", line, 0, [dict(key=key, text=answer)])
            yield
            api.send_npc_dialog_response.assert_called_with(key)
            self.ui(63, c=1)
        self.quest("Переодеться в рабочую форму")
        yield from self.at("locker")
        self.dialog("Работа шахтера", "Вы хотите устроиться на работу шахтера?")
        yield from self.until(lambda: api.SendDialogResponse.call_count == 5)
        api.SendDialogResponse.assert_called_with(r=1, i="")
        self.ui(39, c=1)
        yield from self.at("ore")
        self.ui(31, o=1, g=1, p_title="Раскопка руды", p_start=50, p_max=100, p_max_bar=100)
        yield
        self.assertEqual(self.details()["tutorial"], "mine_progress")
        self.ui(31, o=1, g=2)
        yield
        self.assertEqual(self.details()["tutorial"], "mine_wait_input")
        self.assertNotIn("ore_delivered_kg", self.details()["tutorial_work"])
        self.quest("Сдайте руду на ленту")
        yield from self.at("belt")
        self.ui(39, c=1)
        self.emit("on_chat", "Вы доставили руду 17 кг")
        self.dialog("Рабочий день - Завершен", "Рабочий день был завершён.", "Хорошо", "")
        yield from self.until(lambda: api.SendDialogResponse.call_count == 6)
        api.SendDialogResponse.assert_called_with(r=1, i="")
        self.quest("Уволиться с работы и сдать форму")
        yield from self.at("foreman")
        self.emit(
            "on_npc",
            "Прораб - Кириллыч",
            "Уже хочешь уволиться? Быстро однако...",
            0,
            [dict(key=11, text="Остаться"), dict(key=12, text="Уволиться")],
        )
        yield
        api.send_npc_dialog_response.assert_called_with(12)
        self.emit("on_chat", "Ваш рабочий день завершен. Было добыто 17 кг. руды и заработано 250 рублей.")
        self.quest("Выйти из шахты")
        yield from self.at("mine_exit")
        self.position(POINTS["mine_return"][0])
        yield from self.board_again("home_road")
        self.quest(RETURN_TASK, NPC)
        yield from self.transfer("home_road", "home_park")
        yield from self.leave_car("farewell")
        self.quest(RETURN_TASK, NPC)
        presses = api.pickup_interact.call_count
        yield from self.until(lambda: api.pickup_interact.call_count > presses)
        self.npc("С возвращением")
        yield
        api.send_npc_dialog_response.assert_called_with(9)
        self.quest(GIFT)
        yield
        work = self.details()["tutorial_work"]
        for flag in (
            "fuel_next_task",
            "canister_next_task",
            "repair_next_task",
            "ore_task_seen",
            "fuel_canister_requested",
            "shop_repair_requested",
            "mine_job_requested",
            "mine_end_requested",
        ):
            self.assertTrue(work[flag])
        self.assertEqual((work["fuel_liters"], work["ore_delivered_kg"], work["shift_rubles"]), (107, 17, 250))
        self.assertEqual(self.details()["tutorial_gift"], {"stage": "prompt"})
        self.assertEqual(api.sendchat.call_args_list, [call("/e"), call("/buy"), call("/buy")])
        self.assertEqual(api.send_notification_response.call_count, 2)
        api.setbotfood.assert_called_once_with(42)

    def test_complete_worker_sequence_with_game_confirmations(self):
        self.replay(self.mine_and_home(), mode="auto", levelup=False, test=True)

    def test_auto_other_spawn_preserves_its_food_budget_and_local_markers(self):
        api = self.api
        npc, stand, counter = (700, 900, 20), (695, 905, 20), (718, 912, 20)

        def events():
            self.position(stand)
            api.getall3dtextlabels.return_value = {
                11: dict(
                    text="Дядя Слава Подойдите для взаимодействия",
                    x=npc[0],
                    y=npc[1],
                    z=npc[2],
                    attached_player_id=65535,
                    attached_vehicle_id=65535,
                )
            }
            self.quest(APPROACH_TASK, npc)
            yield from self.until(lambda: api.pickup_interact.called)
            self.npc("Рад встрече")
            yield from self.until(lambda: api.send_npc_dialog_response.called)
            api.getallpickups.return_value = {70: dict(x=718, y=912, z=20, model_id=19132, spawn_type=23)}
            self.quest(KIOSK_TASK, counter)
            yield from self.until(lambda: api.pickup_interact.call_count == 2)
            api.pickup_interact.assert_called_with(70)
            self.ui(3, o=1, items=FOOD)
            yield
            api.setbotfood.assert_not_called()
            self.ui(3, o=1, items=[*FOOD, dict(name="Хот-дог", id=5, price=100)])
            yield from self.until(lambda: api.setbotfood.called)
            api.setbotfood.assert_called_once_with(5)
            self.quest(RETURN_TASK, npc)
            yield from self.until(lambda: api.pickup_interact.call_count == 3)
            self.assertEqual([move.args for move in api.MoveToCoord.call_args_list], [npc, counter, npc])
            self.assertIsNone(self.details()["test_timeline"])

        self.replay(events(), mode="auto", levelup=False)
        api.sendchat.assert_not_called()

    def test_auto_disabled_still_uses_original_skip_command(self):
        def events():
            self.quest(APPROACH_TASK, NPC)
            yield
            yield

        self.replay(events(), tutorial=False, mode="auto", levelup=False)
        self.api.sendchat.assert_called_once_with("/stopq")
        self.api.MoveToCoord.assert_not_called()

    def test_levelup_manual_command_pauses_kiosk_across_hud_changes(self):
        def events():
            self.kiosk()
            control = self.profile.with_name("control_request.json")
            control.write_text(json.dumps({"time": time.time(), "action": "chat", "value": "/stopq"}))
            yield
            self.ui(39, c=1)
            self.quest(KIOSK_TASK)
            self.ui(3, o=1, items=FOOD)
            yield
            yield
            self.assertEqual(self.details()["tutorial"], "manual_stage")
            self.assertIn("запрещён", self.details()["control_result"])

        self.replay(events())
        self.api.sendchat.assert_not_called()
        self.api.setbotfood.assert_not_called()
        self.api.MoveToCoord.assert_not_called()

    def test_new_levelup_character_cannot_order_on_unexpected_kiosk_task(self):
        def events():
            self.kiosk()
            self.ui(3, o=1, items=FOOD)
            yield
            yield

        self.replay(events(), mode="auto")
        self.assertEqual(self.details()["tutorial"], "start_required")
        self.api.setbotfood.assert_not_called()
        self.api.MoveToCoord.assert_not_called()

    def test_terminal_disconnect_keeps_last_confirmations_and_stops_actions(self):
        def events():
            self.quest("Заправить автомобиль")
            self.emit("on_game_text", 1, 2, "Сумма: 0 rub Литров: 107")
            self.quest(GIFT)
            self.emit("on_story_cases", [1])
            self.emit("on_story_prizes", [7])
            self.ui(13, o=1, i="Награды получены в «Добычу»")
            self.ui(13, o=1, i="Вы получили 300 рублей")
            self.emit("on_disconnect")
            yield

        self.replay(events(), disconnected=True)
        details = self.details()
        self.assertEqual(details["last_tutorial_task"], GIFT)
        self.assertEqual(details["tutorial_gift"], {"stage": "notified", "rubles": 300})
        self.assertEqual(details["tutorial_work"]["fuel_liters"], 107)
        self.api.session.send_json.assert_not_called()

    def test_existing_character_resumes_at_counter_and_waits_for_npc_label(self):
        from story_kiosk import START

        api = self.api

        def events():
            self.position(PATH[-1])
            labels = api.getall3dtextlabels.return_value
            api.getall3dtextlabels.return_value = {}
            self.kiosk()
            yield from self.until(lambda: api.pickup_interact.called)
            api.pickup_interact.assert_called_once_with(2049)
            self.ui(3, o=1, items=FOOD)
            yield from self.until(lambda: api.setbotfood.called)
            api.setbotfood.assert_called_once_with(42)
            self.quest(RETURN_TASK, NPC)
            yield from self.at("back")
            yield
            self.assertEqual(self.details()["slava_previous_point"], list(START))
            api.pickup_interact.assert_called_once_with(2049)
            api.getall3dtextlabels.return_value = labels
            yield from self.until(lambda: api.pickup_interact.call_count == 2)
            api.pickup_interact.assert_called_with(18)

        self.replay(events())

    def test_unconfirmed_kiosk_order_survives_disconnect(self):
        def events():
            self.position(PATH[-1])
            self.kiosk()
            self.ui(3, o=1, items=FOOD)
            yield from self.until(lambda: self.api.setbotfood.called)
            self.emit("on_disconnect")
            yield

        self.replay(events(), disconnected=True)
        self.assertTrue(self.pending.exists())
        self.api.setbotfood.assert_called_once_with(42)
