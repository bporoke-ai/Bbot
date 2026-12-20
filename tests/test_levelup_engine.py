"""Exercise the same pinned PyRakBR API used by Level UP, with no transport."""

import sys
import unittest
from unittest.mock import Mock, call, patch

import rakbot
import story_live
from story_actions import StoryActions
from story_kiosk import GUIDE_CLOSE_PACKET, KioskRun, close_tutorial_guide
from story_medkit import BUY, USE, DOOR, FirstShop


@unittest.skipUnless((rakbot.ENGINE / "bot.py").is_file(), "requires cached PyRakBR (rakbot.prepare_engine())")
class PinnedEngineTests(unittest.TestCase):
    def setUp(self):
        modules = patch.dict(sys.modules)
        modules.start()
        self.addCleanup(modules.stop)
        path = patch.object(sys, "path", [str(rakbot.ENGINE), *sys.path])
        path.start()
        self.addCleanup(path.stop)
        from samp.api import BotAPI

        self.session = Mock()
        self.session.connected = True
        self.session.is_connected.return_value = True
        self.session.send_json.return_value = True
        self.session.chat.get_last_dialog.return_value = None
        self.player = self.session.players.bot
        self.player.get_position.return_value = DOOR
        self.player.get_target_position.return_value = None
        self.player.interior = 1
        self.player.sync_state = "onfoot"
        self.api = BotAPI(self.session)

    def test_medkit_live_slot_and_engine_payload(self):
        shop = FirstShop()
        shop.quest(BUY)
        shop.quest(USE)
        with patch.object(self.api, "sendchat", wraps=self.api.sendchat) as chat:
            for now in (0, 1):
                shop.tick(self.api, self.session, {}, False, now)
            chat.assert_called_once_with("/inv")
        shop.ui(33, dict(o=1, i=0, it=[58, 1, 0, 0, 0, 22, 1, 7, 0, 0]), 1, 1)
        shop.tick(self.api, self.session, {}, False, 2.79)
        self.session.send_json.assert_not_called()
        for now in (3, 4):
            shop.tick(self.api, self.session, {}, False, now)
        self.session.send_json.assert_called_once_with(
            33, {"t": 19, "ga": 22, "s": 7, "os": 7}, packet_name="interface_medkit_use"
        )
        actual = self.session.send_json.call_args.args
        self.assertTrue(self.api.inventory_action(22, 19, position=7, old_position=7))
        self.assertEqual(self.session.send_json.call_args.args, actual)

    def test_original_guide_reliability_and_food_request(self):
        from samp.sender import PACKET_DELIVERY, REL, get_delivery_params

        with patch.dict(PACKET_DELIVERY):
            original = PACKET_DELIVERY["interface_sync"]
            rakbot.configure_guide_delivery()
            self.assertEqual(PACKET_DELIVERY["interface_sync"], original)
            self.assertEqual(get_delivery_params(GUIDE_CLOSE_PACKET), (REL, *original[1:]))
            self.assertTrue(close_tutorial_guide(self.api))
        run = KioskRun(story=True)
        run.receive(
            dict(o=1, items=[dict(name="Чай", id=32, price=10), dict(name="Сосиска в тесте", id=42, price=580)])
        )
        actions = StoryActions.load(levelup_story=True)
        for _ in range(2):
            actions.tick_kiosk(self.api, run, {}, [], None, True)
        self.assertEqual(
            self.session.send_json.call_args_list,
            [
                call(87, {"c": 1}, packet_name=GUIDE_CLOSE_PACKET),
                call(3, {"t": 1, "r": 42}, packet_name="interface_shop_food"),
            ],
        )

    def test_free_rental_row_includes_live_dialog_header(self):
        self.session.chat.get_last_dialog.return_value = dict(
            dialog_id=77,
            dialog_style=5,
            dialog_title="Вызов транспорта",
            dialog_button1="Выбрать",
            dialog_info="Номер\tМашина\tЦена\n1.\tТакси\t500\n2.\tЛасточка дяди Славы\tБесплатно",
        )
        action = story_live.vehicle_dialog_action("Подойти к парковке автомобилей", self.api.GetDialog())
        self.assertTrue(story_live.execute(self.api, action))
        self.assertEqual(self.session.send_json.call_args.args[0], 10)
        self.assertEqual(self.session.send_json.call_args.args[1]["l"], 1)
