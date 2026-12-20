"""Tutorial-only mine state machine for LevelUP.

The live minigame adapter contract is deliberately separate from PyRakBR's
known APIs. No packet IDs, successful hit flags, or ore grants are guessed.
"""
import math
import time

MINE_STAGES = frozenset({"enter_mine", "uniform", "deliver_ore", "quit_mine", "exit_mine"})


def finite(v):
    return type(v) in (float, int) and math.isfinite(v)


class MineController:
    def __init__(self, clock=None):
        self.clock = clock or time.monotonic
        self.rounds = set()
        self.status = "Шахта: ожидание задания"
        self.last_phase = None
        self.last_progress = None

    def tick(self, api, stage, state):
        """One tick; reads actual UI state, presses only an offered live target.
        State is from a test-server/client adapter; see SLAVA_MINE.md.
        """
        if stage != "uniform" or not isinstance(state, dict):
            return None
        phase = state.get("phase")
        self.last_phase = phase
        if phase == "digging":
            p = state.get("progress")
            if finite(p) and 0 <= p <= 100:
                self.last_progress = p
                self.status = f"Раскопка руды: {p:g}%"
            else:
                self.status = "Раскопка руды · жду шкалу мини-игры"
            return None
        if phase == "success":
            self.status = "Шахта: добыча подтверждена интерфейсом; ждём задание сдачи"
            return None
        if phase == "failed":
            self.status = "Шахта: неудачный раунд; ждём новое серверное состояние"
            return None
        if phase != "timing":
            return None
        round_id = state.get("round_id")
        if type(round_id) not in (int, str) or round_id == "" or round_id in self.rounds:
            return None
        x, lo, hi, at = (state.get(k) for k in ("pointer", "green_start", "green_end", "sampled_at"))
        if not all(finite(v) for v in (x, lo, hi, at)) or not 0 <= lo < hi <= 1 or not 0 <= x <= 1:
            self.status = "Шахта: некорректное состояние мини-игры"
            return None
        age = self.clock() - at
        if not 0 <= age <= 0.12:
            self.status = "Шахта: устаревшие данные мини-игры"
            return None
        if state.get("open") is not True:
            return None
        press = getattr(api, "press_story_mine_timing", None)
        if not callable(press):
            self.status = "Шахта: отсутствует адаптер нажатия мини-игры"
            return None
        self.status = "Шахта: ожидание зелёной зоны"
        margin = min((hi-lo)*0.15, 0.025)
        if not lo + margin <= x <= hi - margin:
            return None
        # The adapter rechecks round_id and the live UI atomically at press time.
        # This is an ordinary button press, not a reported success result.
        self.rounds.add(round_id)
        try:
            result = press(round_id)
        except Exception as exc:
            self.status = "Шахта: ошибка нажатия " + type(exc).__name__
        else:
            if result == "mine_not_sent":
                self.rounds.discard(round_id)
                self.status = "Шахта: состояние изменилось до отправки; ждём свежую метку"
                return None
            self.status = ("Шахта: нажатие отклонено" if result is False
                           else "Шахта: нажатие отправлено; ждём результат раунда")
        return self.status
