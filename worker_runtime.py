"""Worker-local optimizations for the pinned PyRakBR engine, adapted from RakSAMP."""
import struct

_SCORE = struct.Struct("<HiI")


def read_bits(self, count):
    """Read a big-endian bit range without a Python loop per bit."""
    if count < 0:
        raise ValueError("count must be >= 0")
    if not count:
        return 0
    start = self.bitpos
    end = start + count
    buf = self._buffer
    if end > len(buf) * 8:
        raise EOFError("No more bits")
    value = int.from_bytes(buf[start >> 3:(end + 7) >> 3], "big")
    self.bitpos = end
    if (start | end) & 7:
        value = (value >> (-end & 7)) & ((1 << count) - 1)
    return value


def scores_and_pings(stream):
    # Leave an incomplete final row untouched, just like the engine.
    size = stream.remaining_bits // (8 * _SCORE.size) * _SCORE.size
    return {"scores_and_pings": [
        {"player_id": player, "score": score, "ping": ping}
        for player, score, ping in _SCORE.iter_unpack(stream.read_bytes(size))
    ]}


def configure_worker(parsers, *, tutorial, levelup, cbt2):
    entry = parsers.get(374)
    if isinstance(entry, tuple) and entry[0] == "update_scores_and_pings":
        from core.bitstream import BitStream
        BitStream.read_bits = read_bits
        parsers[374] = (entry[0], scores_and_pings)

    if levelup or cbt2:
        return 20, {}
    if tutorial:
        return 25, {}
    # Only back off idle on-foot sync. Keep the normal moving and vehicle rates.
    return 15, dict(sync_idle_after_min=4.0, sync_idle_after_max=6.0,
                    sync_idle_backoff_factor_min=1.25, sync_idle_backoff_factor_max=1.35,
                    player_idle_interval_multiplier_min=1.8, player_idle_interval_multiplier_max=2.2)
