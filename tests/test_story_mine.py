import unittest
from story_mine import MineController
from story_actions import StoryActions, foreman_answer
from test_story_actions import API, dialog

class MineAPI(API):
    def __init__(self):
        super().__init__()
        self.state = None
    def get_story_mine_state(self):
        return self.state
    def press_story_mine_timing(self, round_id):
        self.calls.append(("timing", round_id))
        return True
    def StopMoveToCoord(self):
        self.calls.append(("stop",))
        self.target = None

def sample(round_id=1, pointer=.5, **kw):
    return dict(phase="timing", open=True, round_id=round_id, pointer=pointer,
                green_start=.4, green_end=.6, sampled_at=10.0) | kw

class MineTests(unittest.TestCase):
    def test_multiple_rounds(self):
        a=MineController(clock=lambda:10.01); api=MineAPI()
        a.tick(api,"uniform",sample(1,.2))
        self.assertEqual(api.calls,[])
        a.tick(api,"uniform",sample(1,.5))
        a.tick(api,"uniform",sample(1,.5))
        a.tick(api,"uniform",{"phase":"digging","progress":68})
        self.assertEqual(a.last_progress,68)
        a.tick(api,"uniform",sample(2,.5))
        self.assertEqual(api.calls,[("timing",1),("timing",2)])

    def test_stale_invalid_closed_wrong_stage(self):
        a=MineController(clock=lambda:10.01); api=MineAPI()
        for state in [sample(sampled_at=9),sample(pointer=float("nan")),sample(open=False),
                      sample(green_end=.3),sample(pointer=.401),sample(sampled_at=11)]:
            a.tick(api,"uniform",state)
        a.tick(api,"deliver_ore",sample())
        self.assertEqual(api.calls,[])

    def test_no_adapter_no_fake_hit(self):
        a=MineController(clock=lambda:10.01); api=API()
        a.tick(api,"uniform",sample())
        self.assertEqual(api.calls,[])
        self.assertIn("адаптер",a.status)

    def test_foreman_choices(self):
        name="Прораб - Кириллыч"
        self.assertEqual(foreman_answer("enter_mine",(name,"Что же, за работу!",[{"text":"За работу!","key":3}])),3)
        self.assertEqual(foreman_answer("enter_mine",(name,"После того как выкопал руду...",[{"text":"Далее","key":4}])),4)
        quit=(name,"Уже хочешь уволиться? Быстро однако...",[{"text":"Остаться","key":9},{"text":"Уволиться","key":7}])
        self.assertIsNone(foreman_answer("uniform",quit))
        self.assertEqual(foreman_answer("quit_mine",quit),7)

    def test_live_mine_flow(self):
        api=MineAPI(); a=StoryActions(); a.mine.clock=lambda:10.01
        api.state=sample()
        a.tick_mine(api,"uniform",[],(0,0,0),False)
        self.assertEqual(api.calls,[])
        api.dialog=dialog("Работа шахтера","Вы хотите устроиться на работу шахтера?","Да","Нет",0)
        a.tick_dialog(api,"uniform",api.dialog)
        api.dialog=None
        api.target=(1,1,1)
        a.tick_mine(api,"uniform",[],(0,0,0),False)
        self.assertEqual(api.calls[-1],("stop",))
        a.tick_mine(api,"uniform",[],(0,0,0),False)
        self.assertEqual(api.calls[-1],("timing",1))
        api.state={"phase":"success"}
        a.tick_mine(api,"uniform",[],(0,0,0),False)
        self.assertIn("ждём задание",a.status)
        a.disconnect()
        api.state=sample(2)
        a.tick_mine(api,"uniform",[],(0,0,0),True)
        self.assertNotIn(("timing",2),api.calls)

    def test_live_checkpoint_disambiguation(self):
        api=API(); a=StoryActions()
        api.dialog=dialog("Работа шахтера","Вы хотите устроиться на работу шахтера?","Да","Нет",0)
        a.tick_dialog(api,"uniform",api.dialog)
        labels=[{"text":"Место добычи руды","position":[4,0,0]},{"text":"Место добычи руды","position":[9,0,0]}]
        a.tick_mine(api,"uniform",labels,(0,0,0),True)
        self.assertEqual(len(api.calls),1)
        a.tick_mine(api,"uniform",labels,(0,0,0),True,checkpoint=(9,0,0))
        self.assertEqual(api.calls[-1][1],(9,0,0))

if __name__=="__main__":
    unittest.main()
