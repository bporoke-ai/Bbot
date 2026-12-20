"""Offline rehearsal of the observed tutorial. No networking or engine imports."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Step:
    at: int
    action: str
    confirmation: str


# Approximate sample times in the recording; action/confirmation names are
# local QA vocabulary, NOT game interface IDs or protocol events.
STEPS = (
    Step(0, 'approach_slava', 'slava_dialog'),
    Step(0, 'answer_slava', 'kiosk_task'),
    Step(10, 'approach_kiosk', 'food_menu'),
    Step(10, 'buy_food', 'return_task'),
    Step(20, 'return_to_slava', 'slava_dialog'),
    Step(20, 'answer_slava', 'parking_task'),
    Step(30, 'approach_parking', 'vehicle_menu'),
    Step(30, 'call_vehicle', 'assigned_vehicle'),
    Step(40, 'enter_vehicle', 'seated'),
    Step(50, 'start_engine', 'engine_running'),
    Step(50, 'drive_to_first_shop', 'first_shop_arrival'),
    Step(110, 'enter_first_shop', 'shop_interior'),
    Step(110, 'interact_first_shop', 'shop_task_complete'),
    Step(120, 'leave_first_shop', 'outside_shop'),
    Step(150, 'enter_vehicle', 'seated'),
    Step(160, 'drive_to_service', 'service_arrival'),
    Step(200, 'complete_service', 'service_task_complete'),
    Step(230, 'drive_to_fuel', 'fuel_arrival'),
    Step(270, 'complete_fuel_task', 'fuel_task_complete'),
    Step(300, 'enter_second_shop', 'shop_interior'),
    Step(310, 'interact_second_shop', 'shop_task_complete'),
    Step(320, 'leave_second_shop', 'outside_shop'),
    Step(330, 'enter_vehicle', 'seated'),
    Step(360, 'drive_to_arzamas', 'arzamas_arrival'),
    Step(380, 'drive_to_mine', 'mine_arrival'),
    Step(420, 'enter_mine', 'mine_interior'),
    Step(460, 'change_uniform', 'uniform_on'),
    Step(480, 'mine_ore', 'ore_collected'),
    Step(500, 'deliver_ore', 'ore_delivered'),
    Step(510, 'quit_and_return_uniform', 'uniform_off'),
    Step(530, 'leave_mine', 'outside_mine'),
    Step(560, 'enter_vehicle', 'seated'),
    Step(590, 'drive_to_slava', 'slava_arrival'),
    Step(740, 'complete_case_tutorial', 'tutorial_end'),
)


class Replay:
    """One action per step; only a matching confirmation advances the replay."""
    def __init__(self):
        self.index = 0
        self.pending = False
        self.failed = None

    @property
    def done(self):
        return self.index == len(STEPS)

    def request(self):
        if self.done or self.failed or self.pending:
            return None
        self.pending = True
        return self.index, STEPS[self.index].action

    def confirm(self, index, event):
        if self.done or self.failed or not self.pending or index != self.index:
            return False
        if event != STEPS[self.index].confirmation:
            return False
        self.index += 1
        self.pending = False
        return True

    def fail(self, reason):
        if not self.done:
            self.failed = str(reason) or 'unknown'


def main():
    replay = Replay()
    while not replay.done:
        index, action = replay.request()
        step = STEPS[index]
        # Synthetic acknowledgement for offline rehearsal only.
        if not replay.confirm(index, step.confirmation):
            raise RuntimeError(f"Unexpected confirmation at step {index + 1}")
        print(f'{index + 1:02d}/{len(STEPS)} {action} -> {step.confirmation}')
    print('OFFLINE REPLAY COMPLETE (not a live game test)')


if __name__ == '__main__':
    main()
