"""Fixed synthetic input, independent of the simulator's expected events."""
import unittest
from dataclasses import asdict
from unittest.mock import patch

from slava_sim import Event, Tutorial


# Each row represents one Replay step, with extra local events around the shops.
SCRIPT = (
    ('approach_slava', 'slava_dialog'),
    ('answer_slava', 'kiosk_task'),
    ('approach_kiosk', 'food_menu'),
    ('buy_food', 'return_task'),
    ('return_to_slava', 'slava_dialog'),
    ('answer_slava', 'parking_task'),
    ('approach_parking', 'vehicle_menu'),
    ('call_vehicle', 'assigned_vehicle'),
    ('enter_vehicle', 'seated'),
    ('start_engine', 'engine_running'),
    ('drive_to_first_shop', 'first_shop_arrival'),
    ('enter_first_shop', 'shop_interior'),
    ('interact_first_shop', 'medkit_bought', 'medkit_used', 'shop_task_complete'),
    ('leave_first_shop', 'outside_shop'),
    ('enter_vehicle', 'call_finished', 'seated'),
    ('drive_to_service', 'service_arrival'),
    ('complete_service', 'service_task_complete'),
    ('drive_to_fuel', 'fuel_arrival'),
    ('complete_fuel_task', 'refueled', 'left_station', 'call_finished', 'canister_task',
     'canister_bought', 'fuel_task_complete'),
    ('enter_second_shop', 'shop_interior'),
    ('interact_second_shop', 'repair_kit_bought', 'shop_task_complete'),
    ('leave_second_shop', 'outside_shop'),
    ('enter_vehicle', 'seated'),
    ('drive_to_arzamas', 'arzamas_arrival'),
    ('drive_to_mine', 'mine_arrival'),
    ('enter_mine', 'mine_interior'),
    ('change_uniform', 'foreman_tour_finished', 'uniform_on'),
    ('mine_ore', 'slider_first', 'slider_second', 'ore_collected'),
    ('deliver_ore', 'ore_delivered'),
    ('quit_and_return_uniform', 'foreman_quit_accepted', 'uniform_off'),
    ('leave_mine', 'outside_mine'),
    ('enter_vehicle', 'seated'),
    ('drive_to_slava', 'slava_arrival'),
    ('complete_case_tutorial', 'tutorial_end'),
)


class StoryQA(unittest.TestCase):
    def setUp(self):
        self.sim = Tutorial()

    def send(self, index, name, vehicle=None, **data):
        return self.sim.tick(Event(self.sim.attempt, index, name, vehicle, **data))

    def play(self, until=len(SCRIPT)):
        s = self.sim
        for index in range(s.replay.index, until):
            action, *events = SCRIPT[index]
            self.assertEqual((s.phase, s.action), ('story', action))
            if action.startswith('drive_to_'):
                self.assertTrue(s.seated, action)
            for name in events:
                self.assertIsNone(s.open_case())
                self.assertEqual(s.inventory.cases, 0)
                car = 'qa_car' if name in ('assigned_vehicle', 'seated') else None
                data = {'refueled': {'liters': 107}, 'slider_first': {'slider': (116, 168.5, 179)},
                        'slider_second': {'slider': (168, 198.5, 235)}}.get(name, {})
                self.assertTrue(self.send(index, name, car, **data), (index, name, s.error))
                if name == 'medkit_bought':
                    self.assertEqual(s.inventory.medkits, 1)
                elif name == 'medkit_used':
                    self.assertEqual(s.inventory.medkits, 0)
                elif name == 'repair_kit_bought':
                    self.assertEqual(s.inventory.repair_kits, 1)
                elif name == 'refueled':
                    self.assertEqual(s.fuel_liters, 112)
                elif name == 'canister_bought':
                    self.assertEqual(s.inventory.canisters, 1)
                elif name.startswith('slider_'):
                    self.assertEqual(s.inventory.ore, 0)
                elif name == 'ore_collected':
                    self.assertEqual((s.inventory.uniform, s.inventory.ore), (True, 1))
                elif name == 'ore_delivered':
                    self.assertEqual((s.inventory.uniform, s.inventory.ore), (True, 0))
                elif name == 'uniform_off':
                    self.assertFalse(s.inventory.uniform)
            self.assertEqual(s.replay.index, index + 1)

    def test_full_story(self):
        s = self.sim
        before = asdict(s.inventory)
        self.assertEqual((s.replay.index, s.seated), (0, False))
        self.assertEqual(before, dict(cases=0, medkits=0, ore=0, uniform=False,
                                      repair_kits=0, canisters=0, rewards={}))
        self.play()
        ready = asdict(s.inventory)
        self.assertTrue(s.replay.done)
        self.assertEqual(s.phase, 'case_ready')
        self.assertEqual(ready, dict(before, cases=1, repair_kits=1, canisters=1))
        self.assertFalse(self.send(34, 'reward_confirmed'))
        self.assertEqual(s.open_case(), 'qa_star')
        opened = asdict(s.inventory)
        self.assertEqual(opened, dict(ready, cases=0))
        self.assertIsNone(s.open_case())
        self.assertEqual(s.phase, 'reward_pending')
        self.assertTrue(self.send(34, 'reward_confirmed'))
        after = asdict(s.inventory)
        self.assertEqual(after, dict(opened, rewards={'training-case-1': 'qa_star'}))
        self.assertEqual(s.phase, 'complete')
        self.assertFalse(self.send(34, 'reward_confirmed'))
        s.restart()
        self.assertIsNone(s.open_case())
        self.assertFalse(self.send(34, 'reward_confirmed'))
        self.assertEqual(asdict(s.inventory), after)
        self.assertIsNone(s.waiting_for)
        print(f'steps={s.replay.index} phase={s.phase} draw={s.draw}')
        for label, snapshot in zip(('start', 'ready', 'opened', 'confirmed'),
                                   (before, ready, opened, after)):
            print(label, snapshot)

    def test_overfill_and_duplicate_fuel(self):
        self.play(18)
        self.assertFalse(self.send(18, 'refueled', liters=112))
        self.assertEqual(self.sim.fuel_liters, 5)
        self.assertTrue(self.send(18, 'refueled', liters=100))
        self.assertFalse(self.send(18, 'refueled', liters=1))
        self.assertEqual(self.sim.fuel_liters, 105)

    def test_mine_rejects_miss_repeat_and_early_ore(self):
        self.play(27)
        self.assertFalse(self.send(27, 'slider_first', slider=(100, 202, 180)))
        self.assertTrue(self.send(27, 'slider_first', slider=(100, 140, 180)))
        self.assertFalse(self.send(27, 'slider_first', slider=(100, 140, 180)))
        self.assertFalse(self.send(27, 'ore_collected'))
        self.assertEqual(self.sim.inventory.ore, 0)
        self.assertTrue(self.send(27, 'slider_second', slider=(200, 220, 270)))
        self.assertTrue(self.send(27, 'ore_collected'))
        self.assertEqual(self.sim.inventory.ore, 1)

    def test_after_medkit_requires_new_seat_confirmation(self):
        s = self.sim
        self.play(14)
        self.assertFalse(s.seated)
        self.assertFalse(self.send(14, 'seated', 'qa_car'))  # call not finished
        self.assertTrue(self.send(14, 'call_finished'))
        self.assertFalse(self.send(8, 'seated', 'qa_car'))  # stale initial boarding
        self.assertFalse(self.send(14, 'seated', 'other_car'))
        self.assertEqual((s.replay.index, s.seated), (14, False))
        self.assertTrue(self.send(14, 'seated', 'qa_car'))
        self.assertTrue(s.seated)
        self.play()
        self.assertEqual(s.phase, 'case_ready')

    def test_shop_cannot_skip_use_or_repeat_purchase(self):
        self.play(12)
        self.assertTrue(self.send(12, 'medkit_bought'))
        self.assertFalse(self.send(12, 'medkit_bought'))
        self.assertFalse(self.send(12, 'shop_task_complete'))
        self.assertEqual(self.sim.inventory.medkits, 1)
        self.assertTrue(self.send(12, 'medkit_used'))
        self.assertEqual(self.sim.inventory.medkits, 0)
        self.assertFalse(self.send(12, 'medkit_used'))
        self.assertTrue(self.send(12, 'shop_task_complete'))
        self.play(20)
        self.assertTrue(self.send(20, 'repair_kit_bought'))
        self.assertFalse(self.send(12, 'shop_task_complete'))
        self.assertEqual(self.sim.replay.index, 20)

    def test_stalls_have_deadlines_even_with_noise(self):
        for index, noise, expected in (
            (2, 'hint_closed', 'food_menu'),
            (7, 'ambiguous_vehicle', 'assigned_vehicle'),
            (10, 'stopped_short', 'first_shop_arrival'),
            (14, 'vehicle_visible', 'seated'),
            (18, 'left_station', 'refueled'),
            (26, 'uniform_on', 'foreman_tour_finished'),
            (28, 'ore_collected', 'ore_delivered'),
            (29, 'uniform_off', 'foreman_quit_accepted'),
            (33, 'window_visible', 'tutorial_end'),
        ):
            with self.subTest(step=index):
                s = self.sim
                s.restart()
                self.play(index)
                if index == 14:
                    self.assertTrue(self.send(index, 'call_finished'))
                for _ in range(2):
                    self.assertFalse(self.send(index, noise))
                    self.assertEqual(s.phase, 'story')
                self.assertFalse(self.send(index, noise))
                self.assertIn(f'timeout step={index} expected={expected}', s.error)
                self.assertIn(noise, s.error)
                self.assertFalse(s.replay.pending)
                self.assertFalse(self.send(index, expected, 'qa_car'))
                self.assertFalse(s.replay.done)
                self.assertIsNone(s.open_case())
                self.assertEqual(s.inventory.rewards, {})

    def test_cancel_restart_discards_stale_input(self):
        s = self.sim
        stale = Event(s.attempt, 0, 'slava_dialog')
        self.play(12)
        self.assertTrue(self.send(12, 'medkit_bought'))
        s.cancel()
        self.assertFalse(s.replay.pending)
        self.assertIsNone(s.waiting_for)
        self.assertFalse(self.send(12, 'medkit_used'))
        self.assertEqual(s.inventory.medkits, 1)
        s.restart()
        self.assertEqual(s.inventory.medkits, 0)
        self.assertFalse(s.tick(stale))
        self.assertEqual(s.replay.index, 0)
        self.play()
        self.assertEqual(s.phase, 'case_ready')

    def test_missing_reward_and_cancel_resume_same_draw(self):
        s = self.sim
        self.play()
        self.assertEqual(s.open_case(), 'qa_star')
        stale = Event(s.attempt, 34, 'reward_confirmed')
        for _ in range(3):
            s.tick()
        self.assertIn('timeout step=34 expected=reward_confirmed', s.error)
        self.assertFalse(s.tick(stale))
        s.restart()
        s.cancel()
        self.assertIsNone(s.waiting_for)
        s.restart()
        self.assertFalse(s.tick(stale))
        self.assertEqual((s.draw, s.inventory.cases, s.inventory.rewards), ('qa_star', 0, {}))
        self.assertTrue(self.send(34, 'reward_confirmed'))
        self.assertEqual(s.phase, 'complete')

    def test_storage_error_then_retry(self):
        s = self.sim
        self.play()
        s.open_case()
        with patch.object(s.inventory, 'credit', side_effect=OSError('disk full')):
            self.assertFalse(self.send(34, 'reward_confirmed'))
        self.assertEqual(s.phase, 'stopped')
        self.assertEqual(s.error, 'inventory write failed: disk full')
        self.assertEqual(s.inventory.rewards, {})
        print('injected error:', s.error, 'phase:', s.phase, 'rewards:', s.inventory.rewards)
        s.restart()
        self.assertIsNone(s.open_case())
        self.assertTrue(self.send(34, 'reward_confirmed'))
        self.assertEqual(s.inventory.rewards, {'training-case-1': 'qa_star'})

    def test_storage_success_without_entry_is_not_completion(self):
        s = self.sim
        self.play()
        s.open_case()
        with patch.object(s.inventory, 'credit', return_value=True):
            self.assertFalse(self.send(34, 'reward_confirmed'))
        self.assertEqual(s.error, 'inventory entry not confirmed')
        self.assertEqual(s.phase, 'stopped')
        self.assertEqual(s.inventory.rewards, {})
