"""Offline video QA. Input is RGB24 at 480x216, as in the supplied clip.

The detector emits decisions only. It has no game client or network access.
"""
from dataclasses import dataclass

WIDTH, HEIGHT = 480, 216
FRAME_BYTES = WIDTH * HEIGHT * 3


@dataclass(frozen=True)
class Hit:
    left: int
    marker: float
    right: int
    button: tuple = (387, 151)


def locate(frame):
    if len(frame) != FRAME_BYTES:
        return None
    # The unpressed fingerprint is white and becomes green once pressed.
    white = 0
    for y in range(126, 176, 2):
        for x in range(370, 405, 2):
            off = 3 * (y * WIDTH + x)
            if min(frame[off:off+3]) >= 105:
                white += 1
    if not 60 <= white <= 220:
        return None
    green, red = [], []
    for x in range(55, 425):
        greens = reds = 0
        for y in (60, 64, 68):
            off = 3 * (y * WIDTH + x)
            r, g, b = frame[off:off+3]
            greens += g > 65 and g > 1.6*r and g > 1.45*b
            reds += r > 130 and r > 1.9*g and r > 1.9*b
        if greens >= 2:
            green.append(x)
        if reds >= 2:
            red.append(x)
    if not green or not red:
        return None
    left, right = green[0], green[-1]
    # The moving line can occlude a few columns of the green strip.
    if not 35 <= right-left <= 105 or right-left+1-len(green) > 8 or red[-1]-red[0] > 6:
        return None
    return Hit(left, (red[0]+red[-1])/2, right)


class Slider:
    def __init__(self):
        self.last = None
        self.fired = False
        self.gone = 0

    def observe(self, frame):
        sample = locate(frame)
        if sample is None:
            self.gone += 1
            if self.gone >= 8:
                self.fired = False
            self.last = None
            return None
        self.gone = 0
        old, self.last = self.last, sample
        if (self.fired or old is None or sample.marker == old.marker
                or abs(old.left-sample.left) > 6 or abs(old.right-sample.right) > 6):
            return None
        # Keep a margin, including one frame of estimated motion.
        margin = 0.1 * (sample.right - sample.left)
        next_x = sample.marker + (sample.marker - old.marker)
        if all(sample.left + margin <= x <= sample.right - margin for x in (sample.marker, next_x)):
            self.fired = True
            return sample
        return None


if __name__ == "__main__":
    import json
    import sys
    from dataclasses import asdict

    slider = Slider()
    index = 0
    while frame := sys.stdin.buffer.read(FRAME_BYTES):
        if len(frame) != FRAME_BYTES:
            raise SystemExit("incomplete RGB24 frame")
        hit = slider.observe(frame)
        if hit:
            print(json.dumps({"frame": index, "seconds": round(index/15, 3), **asdict(hit)}))
        index += 1
    print(json.dumps({"frames_checked": index}))
