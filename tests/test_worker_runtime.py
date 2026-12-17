import struct
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from worker_runtime import configure_worker, read_bits, scores_and_pings


class WorkerRuntimeTests(unittest.TestCase):
    def test_all_offsets_and_bounds(self):
        buf = bytes.fromhex("90aa02570bfa")
        bits = "".join(f"{byte:08b}" for byte in buf)
        for offset in range(8):
            for end in range(offset, len(bits) + 1):
                stream = SimpleNamespace(bitpos=offset, _buffer=buf)
                self.assertEqual(read_bits(stream, end - offset), int(bits[offset:end] or "0", 2))
                self.assertEqual(stream.bitpos, end)
        for n, error in [(-1, ValueError), (1, EOFError)]:
            with self.assertRaises(error):
                read_bits(stream, n)
            self.assertEqual(stream.bitpos, len(bits))

    def test_parser_preserves_signed_score_unsigned_ping_and_trailing_bits(self):
        rows = [(0, -123, 0xffffffff), (65535, 50, 0)]
        buf = b"".join(struct.pack("<HiI", *r) for r in rows) + b"x"
        class Stream:
            remaining_bits = len(buf) * 8 + 1

            def read_bytes(self, size):
                self.remaining_bits -= size * 8
                return buf[:size]

        parsers = {374: ("update_scores_and_pings", None), 1: ("other", None)}
        with patch.dict("sys.modules", {"core.bitstream": SimpleNamespace(BitStream=Stream)}):
            configure_worker(parsers, tutorial=False, levelup=True, cbt2=False)
        self.assertIs(Stream.read_bits, read_bits)
        self.assertEqual(parsers[1], ("other", None))
        self.assertIs(parsers[374][1], scores_and_pings)
        stream = Stream()
        self.assertEqual(scores_and_pings(stream)["scores_and_pings"], [
            dict(player_id=p, score=s, ping=t) for p, s, t in rows])
        self.assertEqual(stream.remaining_bits, 9)

    def test_idle_backoff_is_scoped(self):
        for tutorial, levelup, cbt2, fps in [(True, True, False, 20), (False, False, True, 20),
                                             (True, False, False, 25), (False, False, False, 15)]:
            actual, options = configure_worker({}, tutorial=tutorial, levelup=levelup, cbt2=cbt2)
            self.assertEqual(actual, fps)
            self.assertEqual(bool(options), fps == 15)
            self.assertNotIn("rate_player", options)
