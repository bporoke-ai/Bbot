"""Offline checks for the bounded previews and compact status cache."""
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import rakbot
from story_gps import GPSFeed
from story_guard import MILESTONES, StoryGuard
from test_cbt_group import load_handlers
from tutorial import is_slava_label


class PreviewTests(unittest.TestCase):
    def test_label_order_filters_priority_and_rounded_ties(self):
        labels = {
            i: dict(x=(i % 4) / 100, y=0, z=0, text=text,
                    attached_player_id=65535, attached_vehicle_id=65535)
            for i, text in enumerate(["Дядя Слава", "Список товаров: /buy", "Обычная"] * 12)
        }
        labels[0]["attached_player_id"] = 1
        labels[1]["x"] = 101
        position = (0, 0, 0)
        for slava, shop in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(slava=slava, shop=shop):
                keys = lambda i: (slava and not is_slava_label(labels[i]["text"]),
                                  shop and "/buy" not in labels[i]["text"],
                                  round(math.dist(position, (labels[i]["x"], 0, 0)), 1))
                expected = sorted(range(2, len(labels)), key=keys)[:10]
                actual = rakbot.nearby_label_preview(labels, position, str, slava, shop)
                self.assertEqual([row["id"] for row in actual], expected)

    def test_pickup_preview_retains_stable_order_and_full_nearby_count(self):
        pickups = {i: dict(x=1.001 + 0.0001 * (39 - i), y=0, z=0,
                           model_id=10 + i, spawn_type=2) for i in range(40)}
        pickups[0]["x"] = 26
        preview, count = rakbot.nearby_pickup_preview(pickups, (0, 0, 0))
        self.assertEqual(count, 39)
        self.assertEqual([row["id"] for row in preview], list(range(1, 16)))
        self.assertEqual(preview[0], {"id": 1, "model": 11, "type": 2,
                                      "position": [1.0, 0, 0], "distance": 1.0})

    def test_goal_uses_distinct_positions_and_prefers_checkpoint(self):
        f = GPSFeed()
        f.enter("drive_shop")
        def marker(x):
            return {"position": [x, 0, 0], "type": 85, "style": 0}
        f.set_icon(1, marker(2))
        f.set_icon(2, marker(2))
        self.assertEqual(f.snapshot()["goal"], (2, 0, 0))
        self.assertFalse(f.snapshot()["ambiguous"])
        f.set_icon(3, marker(3))
        self.assertTrue(f.snapshot()["ambiguous"])
        self.assertIsNone(f.snapshot()["goal"])
        f.set_checkpoint([4, 0, 0, 1])
        self.assertEqual(f.snapshot()["goal"], (4, 0, 0))
        self.assertFalse(f.snapshot()["ambiguous"])

    def test_direct_stage_id_matches_optional_stage_in_snapshot(self):
        guard = StoryGuard()
        self.assertIsNone(guard.stage_id)
        for stage in MILESTONES:
            guard.observe(stage["task"])
            self.assertEqual(guard.stage_id, stage["id"])
            if stage["id"] == "canister":
                guard.observe("Заправить автомобиль из канистры")
                self.assertEqual(guard.stage_id, "canister_use")
                self.assertEqual(guard.snapshot()["stage_id"], "canister_use")
                break
        else:
            self.fail("canister stage not found")


class TelegramMemoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.m = load_handlers()

    def test_legacy_summary_does_not_hold_full_snapshot(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "status.json"
            entry = {"status": path}
            legacy = {"state": "submitted", "position": [1, 2, 3],
                      "screen_text": ["Задание: Пройти обучение"], "events": ["и" * 10000]}
            path.write_text(json.dumps(legacy))
            summary = self.m.read_state_info(entry)
            self.assertEqual(summary, {"state": "submitted", "in_world": True})
            self.assertIs(self.m.read_state_info(entry), summary)
            self.assertEqual(self.m.read_status(entry), legacy)
            path.write_text(json.dumps({"state": "submitted", "in_world": False}))
            self.assertFalse(self.m.world_evidence(self.m.read_state_info(entry)))

    def test_old_compact_state_tracks_changing_status_without_rewrite(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "status.json"
            path.with_name("state.json").write_text('{"state":"submitted"}')
            entry = {"status": path}
            path.write_text('{"state":"submitted","in_world":false}')
            self.assertFalse(self.m.world_evidence(self.m.read_state_info(entry)))
            path.write_text('{"state":"submitted","in_world":true}')
            self.assertTrue(self.m.world_evidence(self.m.read_state_info(entry)))

    def test_batch_summary_preserves_counters_and_reads_only_active(self):
        def entry(state, live=True, **fields):
            return {"process": SimpleNamespace(poll=lambda: None if live else 1),
                    "snapshot": dict(state=state, **fields)}
        entries = dict(enumerate([entry("authenticated", in_world=True), entry("submitted"),
                                  entry("submitted", in_world=True), entry("connecting"),
                                  entry("idle", False)]))
        with patch.object(self.m, "read_state_info", side_effect=lambda e: e["snapshot"]) as read:
            summary = self.m.batch_summary({"bots": entries, "batch_total": 7, "batch_attempted": 5})
        self.assertEqual(read.call_count, 4)
        self.assertEqual(summary.splitlines(), [
            "Запущено процессов: 4/7", "Соединение установлено: 3",
            "🟢 В игре (получены игровые данные): 2", "Вход подтверждён протоколом: 1",
            "Регистрация отправлена, ждём игровые данные: 1", "Ожидают соединения: 1",
            "В очереди: 2", "Не работают: 1"])

    async def test_diagnostics_pages_preserve_text_counts_and_markup(self):
        for length in (0, 3000, 3001, 6000, 6001):
            with self.subTest(length=length):
                body = ("абв" * 2100)[:length]
                reply = AsyncMock()
                first = AsyncMock()
                update = SimpleNamespace(effective_message=SimpleNamespace(reply_text=reply))
                with patch.object(self.m, "show_screen", first):
                    await self.m.show_long_screen(update, "Заголовок", body, "menu")
                first.assert_awaited_once_with(update, "Заголовок\n\n" + body[:3000], reply_markup="menu")
                total = max(1, (length + 2999) // 3000)
                self.assertEqual([call.args[0] for call in reply.await_args_list],
                                 [f"Заголовок ({i}/{total})\n\n" + body[(i - 1) * 3000:i * 3000]
                                  for i in range(2, total + 1)])
