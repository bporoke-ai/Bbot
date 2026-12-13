import unittest

from story_mine import MineController
from story_mine_adapter import MineAdapter, PROTOCOL, NOT_SENT

class Clock:
    def __init__(self):
        self.now=10.0
    def __call__(self):
        return self.now

class API:
    def __init__(self, address="127.0.0.1:7777"):
        self.address=address
        self.connected=True
        self.calls=[]
    def getserveraddress(self):
        return self.address
    def is_connected(self):
        return self.connected
    def send_json(self, interface_id, data):
        self.calls.append((interface_id, data))
        return True

def timing(seq, round_id=1, pointer=.5, **overrides):
    return dict(protocol=PROTOCOL,seq=seq,phase="timing",round_id=round_id,
                open=True,pointer=pointer,green_start=.4,green_end=.6) | overrides

class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.clock=Clock()
        self.api=API()
        self.adapter=MineAdapter({"enabled":True,"server":self.api.address,"interface_id":300},self.clock)
        self.adapter.enter(True)
        self.ui=self.adapter.bind(self.api)
        self.controller=MineController(clock=self.clock)

    def recv(self,data,interface_id=300):
        return self.adapter.receive(self.api,interface_id,data)

    def tick(self):
        return self.controller.tick(self.ui,"uniform",self.ui.get_story_mine_state())

    def test_multiple_rounds_no_faked_success(self):
        self.assertTrue(self.recv(timing(1,pointer=.2)))
        self.tick()
        self.assertEqual(self.api.calls,[])
        self.assertTrue(self.recv(timing(2)))
        self.tick(); self.tick()
        self.assertEqual(self.api.calls,[(300,dict(protocol=PROTOCOL,action="press",round_id=1,seq=2))])
        self.assertEqual(self.ui.get_story_mine_state()["phase"],"timing")
        self.assertTrue(self.recv(dict(protocol=PROTOCOL,seq=3,phase="digging",progress=63)))
        self.tick()
        self.assertEqual(self.controller.last_progress,63)
        self.assertTrue(self.recv(timing(4,round_id=2)))
        self.tick()
        self.assertEqual(len(self.api.calls),2)
        self.assertTrue(self.recv(dict(protocol=PROTOCOL,seq=5,phase="success")))
        self.tick()
        self.assertIn("ждём задание",self.controller.status)

    def test_disabled_wrong_address_wrong_interface(self):
        disabled=MineAdapter({},self.clock)
        disabled.enter(True)
        self.assertFalse(disabled.receive(self.api,300,timing(1)))
        self.assertFalse(self.recv(timing(1),301))
        self.assertFalse(self.adapter.receive(API("other:7777"),300,timing(1)))
        self.assertFalse(self.recv(timing(1,protocol="unknown")))
        self.assertIsNone(self.ui.get_story_mine_state())
        self.assertEqual(self.api.calls,[])

    def test_stale_reordered_close(self):
        self.assertTrue(self.recv(timing(2)))
        self.assertFalse(self.recv(timing(1,pointer=.9)))
        self.clock.now+=.2
        self.assertIsNone(self.ui.get_story_mine_state())
        self.assertEqual(self.ui.press_story_mine_timing(1),NOT_SENT)
        self.assertTrue(self.recv(timing(3)))
        self.assertTrue(self.recv(dict(protocol=PROTOCOL,seq=4,phase="closed")))
        self.assertEqual(self.ui.press_story_mine_timing(1),NOT_SENT)
        self.assertEqual(self.api.calls,[])

    def test_recheck_round_and_position(self):
        self.recv(timing(1))
        self.recv(timing(2,round_id=2,pointer=.9))
        self.assertEqual(self.ui.press_story_mine_timing(1),NOT_SENT)
        self.assertEqual(self.ui.press_story_mine_timing(2),NOT_SENT)
        self.recv(timing(3,round_id=2))
        self.assertTrue(self.ui.press_story_mine_timing(2))
        self.assertEqual(self.ui.press_story_mine_timing(2),NOT_SENT)
        self.assertEqual(len(self.api.calls),1)

    def test_invalid_fresh_state_invalidates_old(self):
        self.recv(timing(1))
        self.assertFalse(self.recv(timing(2,pointer=float("nan"))))
        self.assertIsNone(self.ui.get_story_mine_state())
        self.assertEqual(self.ui.press_story_mine_timing(1),NOT_SENT)
        self.assertFalse(self.recv(timing(3,open=False)))
        self.assertEqual(self.api.calls,[])

    def test_stage_disconnect_and_account_isolation(self):
        self.recv(timing(1))
        other=MineAdapter({"enabled":True,"server":self.api.address,"interface_id":300},self.clock)
        other.enter(True)
        self.assertIsNone(other.snapshot(self.api))
        self.adapter.enter(False)
        self.assertIsNone(self.ui.get_story_mine_state())
        self.assertFalse(self.recv(timing(2)))
        self.adapter.enter(True)
        self.recv(timing(3))
        self.adapter.disconnect()
        self.adapter.enter(True)
        self.assertFalse(self.recv(timing(4)))
        self.assertEqual(self.ui.press_story_mine_timing(1),NOT_SENT)
        self.assertEqual(self.api.calls,[])

    def test_controller_retries_only_locally_unsent(self):
        self.recv(timing(1))
        snapshot=self.ui.get_story_mine_state()
        self.recv(timing(2,pointer=.9))
        self.controller.tick(self.ui,"uniform",snapshot)
        self.assertNotIn(1,self.controller.rounds)
        self.recv(timing(3))
        self.tick(); self.tick()
        self.assertIn(1,self.controller.rounds)
        self.assertEqual(len(self.api.calls),1)

    def test_known_interface_reserved(self):
        a=MineAdapter({"enabled":True,"server":self.api.address,"interface_id":38},self.clock)
        self.assertFalse(a.enabled)

if __name__=="__main__":
    unittest.main()
