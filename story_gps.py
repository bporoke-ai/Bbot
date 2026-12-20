"""Coordinate validation shared by Bbot controls and the kiosk."""
import math


def point(value):
    if (isinstance(value, (tuple, list)) and len(value) == 3
            and all(type(v) in (int, float) and math.isfinite(v) for v in value)):
        return tuple(value)
    return None
