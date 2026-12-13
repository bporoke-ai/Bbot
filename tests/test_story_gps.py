import unittest
from story_gps import GPSFeed, LiveGPSDriver
from story_actions import StoryActions

class API:
    def __init__(self):
        self.target=None
        self.calls=[]
    def getbottargetposition(self): return self.target
    def MoveToCoord(self,*args,**kwargs):
        self.target=args
        self.calls.append(("move",args,kwargs))
        return 1
    def StopMoveToCoord(self):
        self.target=None
        self.calls.append(("stop",))

def live(stage="drive_shop", goal=(100,0,0), current=(10,0,0), nxt=(20,0,0)):
    return {"stage":stage,"goal":goal,"race": (current,nxt) if current is not None else None}

class GPSTests(unittest.TestCase):
    def test_scoped_feed(self):
        f=GPSFeed()
        f.enter("parking")
        f.set_checkpoint([100,0,0,3])
        f.enter("drive_shop")
        self.assertIsNone(f.snapshot()["goal"])
        f.set_icon(1,{"position":[10,0,0],"type":85,"style":0})
        self.assertEqual(f.snapshot()["goal"],(10,0,0))
        f.set_icon(2,{"position":[20,0,0],"type":85,"style":0})
        self.assertTrue(f.snapshot()["ambiguous"])
        self.assertIsNone(f.snapshot()["goal"])
        f.set_checkpoint([30,0,0,1])
        self.assertEqual(f.snapshot()["goal"],(30,0,0))
        f.set_race({"position":[5,0,0],"next":[10,0,0]})
        self.assertEqual(f.snapshot()["race"],((5,0,0),(10,0,0)))
        f.enter("drive_style")
        self.assertIsNone(f.snapshot()["race"])
        self.assertIsNone(f.snapshot()["goal"])
    def test_icon_removal(self):
        f=GPSFeed(); f.enter("drive_shop")
        f.set_icon(1,{"position":[10,0,0],"type":85,"style":0})
        f.set_icon(1,None)
        self.assertIsNone(f.snapshot()["goal"])
    def test_goal_only_does_not_cut_road(self):
        api=API(); d=LiveGPSDriver()
        d.tick(api,"drive_shop",(0,0,0),True,live(current=None))
        self.assertEqual(api.calls,[])
        self.assertEqual(d.goal,(100,0,0))
    def test_order_and_no_duplicate(self):
        api=API(); d=LiveGPSDriver()
        d.tick(api,"drive_shop",(0,0,0),True,live())
        d.tick(api,"drive_shop",(1,0,0),True,live())
        self.assertEqual(len(api.calls),1)
        self.assertEqual(api.calls[0][1],(10,0,0))
        self.assertEqual(api.calls[0][2]["mode"],"vehicle")
        d.tick(api,"drive_shop",(10,0,0),True,live())
        self.assertTrue(d.reached)
        d.tick(api,"drive_shop",(10,0,0),True,live(current=(20,0,0),nxt=(30,0,0)))
        self.assertEqual(api.calls[-1][1],(20,0,0))
    def test_new_checkpoint_before_arrival(self):
        api=API(); d=LiveGPSDriver()
        d.tick(api,"drive_shop",(0,0,0),True,live())
        d.tick(api,"drive_shop",(2,0,0),True,live(current=(20,0,0),nxt=(30,0,0)))
        self.assertIsNotNone(d.failed)
        self.assertEqual(api.calls[-1],("stop",))
    def test_next_not_matching_hint(self):
        api=API(); d=LiveGPSDriver()
        d.tick(api,"drive_shop",(10,0,0),True,live())
        d.tick(api,"drive_shop",(10,0,0),True,live(current=(22.1,0,0)))
        self.assertIsNotNone(d.failed)
        self.assertEqual(api.calls,[])
    def test_far_or_wrong_height(self):
        for target in [(100,0,0),(10,0,5)]:
            api=API(); d=LiveGPSDriver()
            d.tick(api,"drive_shop",(0,0,0),True,live(current=target))
            self.assertIsNotNone(d.failed)
            self.assertEqual(api.calls,[])
    def test_lost_checkpoint_stops(self):
        api=API(); d=LiveGPSDriver()
        d.tick(api,"drive_shop",(0,0,0),True,live())
        d.tick(api,"drive_shop",(1,0,0),True,live(current=None))
        self.assertIsNotNone(d.failed)
        self.assertEqual(api.calls[-1],("stop",))
    def test_stage_change_stops(self):
        api=API(); d=LiveGPSDriver()
        d.tick(api,"drive_shop",(0,0,0),True,live())
        d.enter(api,"medkit_buy")
        self.assertEqual(api.calls[-1],("stop",))
        self.assertIsNone(d.current)
    def test_stage_mismatch_and_driver_not_ready(self):
        api=API(); d=LiveGPSDriver()
        d.tick(api,"drive_shop",(0,0,0),False,live())
        d.tick(api,"drive_shop",(0,0,0),True,live(stage="drive_fuel"))
        self.assertEqual(api.calls,[])
    def test_interruption_no_auto_retry(self):
        api=API(); d=LiveGPSDriver()
        d.tick(api,"drive_shop",(0,0,0),True,live())
        api.target=None
        d.tick(api,"drive_shop",(2,0,0),True,live())
        self.assertIsNotNone(d.failed)
        d.tick(api,"drive_shop",(2,0,0),True,live())
        self.assertEqual(len(api.calls),1)
    def test_actions_integration(self):
        api=API(); a=StoryActions()
        a.tick_route(api,"drive_shop",(0,0,0),True,live_gps=live())
        self.assertEqual(api.calls[0][1],(10,0,0))
        a.disconnect()
        a.tick_route(api,"drive_shop",(10,0,0),True,live_gps=live(current=(20,0,0)))
        self.assertEqual(len(api.calls),1)
