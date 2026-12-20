"""One fictional enrollment. No game client, wall clock, tasks or persistence."""
from dataclasses import dataclass, field

from story_replay import Replay, STEPS


@dataclass
class Inventory:
    cases: int = 0
    medkits: int = 0
    ore: int = 0
    uniform: bool = False
    repair_kits: int = 0
    canisters: int = 0
    # A receipt is also the inventory entry. There is only one case per pupil.
    rewards: dict[str, str] = field(default_factory=dict)

    def credit(self, receipt, item):
        self.rewards.setdefault(receipt, item)


@dataclass(frozen=True)
class Event:
    attempt: int
    step: int
    name: str
    vehicle: str | None = None
    liters: int | None = None
    slider: tuple | None = None


class Tutorial:
    """One tick consumes one event or one idle interval, even for stale input."""
    LIMIT = 3
    RECEIPT = 'training-case-1'
    # Local prerequisites for otherwise coarse replay steps.
    PREREQUISITES = {
        'interact_first_shop': ('medkit_bought', 'medkit_used'),
        'complete_fuel_task': ('refueled', 'left_station', 'call_finished', 'canister_task', 'canister_bought'),
        'interact_second_shop': ('repair_kit_bought',),
        'change_uniform': ('foreman_tour_finished',),
        'mine_ore': ('slider_first', 'slider_second'),
        'quit_and_return_uniform': ('foreman_quit_accepted',),
    }

    def __init__(self):
        self.attempt = 0
        self.replay = Replay()
        self.draw = None
        self.restart()

    def restart(self):
        self.attempt += 1
        self.error = None
        self.remaining = self.LIMIT
        # A finished story is a checkpoint. Preserve the draw and any receipt.
        if not self.replay.done:
            self.inventory = Inventory()
            self.seated = False
            self.vehicle = None
            self.fuel_liters = 5
            self.capacity = 112
            self.replay = Replay()
            self._request()

    def _request(self):
        self.step, self.action = self.replay.request()
        self.prerequisites = list(self.PREREQUISITES.get(self.action, ()))
        # Model the phone call between the first shop exit and boarding.
        if self.action == 'enter_vehicle' and STEPS[self.step - 1].action == 'leave_first_shop':
            self.prerequisites.append('call_finished')

    @property
    def phase(self):
        if self.error:
            return 'stopped'
        if not self.replay.done:
            return 'story'
        if self.inventory.cases:
            return 'case_ready'
        if self.draw is not None and self.inventory.rewards.get(self.RECEIPT) == self.draw:
            return 'complete'
        return 'reward_pending'

    @property
    def waiting_for(self):
        if self.phase == 'story':
            return self.prerequisites[0] if self.prerequisites else STEPS[self.step].confirmation
        if self.phase == 'reward_pending':
            return 'reward_confirmed'
        return None

    def open_case(self):
        if self.phase != 'case_ready':
            return None
        self.inventory.cases -= 1
        self.draw = 'qa_star'  # fixed, no RNG or monetary value
        return self.draw

    def cancel(self):
        if self.phase not in ('complete', 'stopped'):
            self._stop('cancelled')

    def _stop(self, reason):
        self.error = reason
        if not self.replay.done:
            self.replay.fail(reason)
            self.replay.pending = False

    def tick(self, event=None):
        expected = self.waiting_for
        if expected is None:
            return False
        index = self.replay.index
        matches = (isinstance(event, Event) and event.attempt == self.attempt
                   and event.step == index and event.name == expected)
        if matches and expected == 'assigned_vehicle':
            matches = bool(event.vehicle)
        if matches and expected == 'seated':
            matches = self.vehicle is not None and event.vehicle == self.vehicle
        if matches and expected == 'refueled':
            matches = (self.seated and type(event.liters) is int
                       and 0 < event.liters <= self.capacity - self.fuel_liters)
        if matches and expected in ('slider_first', 'slider_second'):
            sample = event.slider
            matches = (self.inventory.uniform and isinstance(sample, tuple) and len(sample) == 3
                       and all(type(v) in (int, float) for v in sample)
                       and 0 <= sample[0] < sample[1] < sample[2] < 480)
        if not matches:
            self.remaining -= 1
            if not self.remaining:
                self._stop(f'timeout step={index} expected={expected} last={event!r}')
            return False

        self.remaining = self.LIMIT
        if self.replay.done:
            try:
                self.inventory.credit(self.RECEIPT, self.draw)
            except OSError as exc:
                self._stop(f'inventory write failed: {exc}')
                return False
            if self.phase != 'complete':
                self._stop('inventory entry not confirmed')
                return False
            return True

        if self.prerequisites:
            item = self.prerequisites.pop(0)
            if item == 'medkit_bought':
                self.inventory.medkits += 1
            elif item == 'medkit_used':
                self.inventory.medkits -= 1
            elif item == 'repair_kit_bought':
                self.inventory.repair_kits += 1
            elif item == 'canister_bought':
                self.inventory.canisters += 1
            elif item == 'refueled':
                self.fuel_liters += event.liters
            return True

        if not self.replay.confirm(index, event.name):
            raise RuntimeError(f'Replay rejected {event}')
        if event.name == 'assigned_vehicle':
            self.vehicle = event.vehicle
        elif event.name == 'seated':
            self.seated = True
        elif event.name in ('shop_interior', 'mine_interior'):
            self.seated = False
        elif event.name == 'uniform_on':
            self.inventory.uniform = True
        elif event.name == 'ore_collected':
            self.inventory.ore += 1
        elif event.name == 'ore_delivered':
            self.inventory.ore -= 1
        elif event.name == 'uniform_off':
            self.inventory.uniform = False

        if self.replay.done:
            self.inventory.cases += 1
        else:
            self._request()
        return True
