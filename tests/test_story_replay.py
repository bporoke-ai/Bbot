import unittest
from story_replay import Replay, STEPS


class ReplayTests(unittest.TestCase):
    def test_complete_replay(self):
        r = Replay()
        for i, step in enumerate(STEPS):
            self.assertEqual(r.request(), (i, step.action))
            self.assertTrue(r.confirm(i, step.confirmation))
        self.assertTrue(r.done)
        self.assertIsNone(r.request())

    def test_wrong_event_does_not_advance(self):
        r = Replay()
        r.request()
        self.assertFalse(r.confirm(0, 'wrong'))
        self.assertEqual(r.index, 0)

    def test_duplicate_request(self):
        r = Replay()
        r.request()
        self.assertIsNone(r.request())

    def test_stale_confirmation(self):
        r = Replay()
        r.request()
        r.confirm(0, STEPS[0].confirmation)
        r.request()
        self.assertFalse(r.confirm(0, STEPS[1].confirmation))
        self.assertEqual(r.index, 1)

    def test_unrequested_confirmation(self):
        r = Replay()
        self.assertFalse(r.confirm(0, STEPS[0].confirmation))

    def test_fail_stops_replay(self):
        r = Replay()
        r.request()
        r.fail('missing interface')
        self.assertFalse(r.confirm(0, STEPS[0].confirmation))
        self.assertIsNone(r.request())
        self.assertFalse(r.done)

    def test_order_and_coverage(self):
        self.assertEqual(len(STEPS), 34)
        self.assertEqual([x.at for x in STEPS], sorted(x.at for x in STEPS))
        self.assertEqual(STEPS[-1].confirmation, 'tutorial_end')


if __name__ == '__main__':
    unittest.main()
