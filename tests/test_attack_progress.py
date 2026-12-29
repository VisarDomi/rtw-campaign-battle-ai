"""Attack orders keep their progress across plans and run down a routing general (2026-12-13 series)."""
import unittest

from eb_ai.battle.executor import AlexanderExecutor
from rome_ai.plan import Event,GroupOrder,Lookahead,Plan,Reflex,ReflexOrder
from rome_ai.protocol import BattleStart,State,Unit


def unit(uid,alliance,x,y,category='cavalry',heading=0,action='idle',soldiers=40):
    return Unit(id=uid,alliance=alliance,name='test',category=category,**{'class':'heavy'},x=x,y=y,heading=heading,
                soldiers=soldiers,max_soldiers=40,morale=.9,fatigue=0,action=action)


def hunt(**extra):
    group=GroupOrder(name='hunters',unit_ids=[1],task='attack',target_unit=20,attack_from='rear',run=True,
                     on_target_lost='halt',lookahead=[Lookahead(in_s=t,expect='hunting') for t in (2,5,10)],**extra)
    return Plan(intent='kill the general',note='',groups=[group])


def orders(executor,plan,units,t):
    return {o.unit:o for o in executor.tick(State(t=t,stage=5,units=units),plan)}


class AttackProgressTests(unittest.TestCase):
    def setUp(self):
        self.executor=AlexanderExecutor(BattleStart(ai_alliance=0))

    def test_a_unit_behind_a_fleeing_target_charges_instead_of_trailing_it(self):
        # The general flees north (heading 0); the hunter is 60 m behind him.
        sent=orders(self.executor,hunt(),[unit(1,0,0,-60),unit(20,1,0,0,'general',action='moving')],1)
        self.assertEqual((sent[1].cmd,sent[1].target),('attack',20))

    def test_a_unit_in_front_still_goes_round(self):
        sent=orders(self.executor,hunt(),[unit(1,0,0,100),unit(20,1,0,0,'general')],1)
        self.assertEqual(sent[1].cmd,'move')

    def test_flank_progress_survives_an_unchanged_plan(self):
        plan=hunt()
        self.executor.new_plan(plan)
        orders(self.executor,plan,[unit(1,0,200,-200),unit(20,1,0,0,'general')],1)
        self.executor.flanked.add(1)  # reached the rear
        self.executor.new_plan(hunt())  # the same group again (an edit that keeps it)
        self.assertIn(1,self.executor.flanked)
        self.executor.new_plan(hunt(melee=True))  # changed: starts afresh
        self.assertNotIn(1,self.executor.flanked)

    def test_a_fired_reflex_stays_fired_while_its_group_is_kept(self):
        reflex=Reflex(event=Event(type='after',seconds=1),order=ReflexOrder(type='withdraw'))
        plan=hunt(reflexes=[reflex]);units=[unit(1,0,0,-60),unit(20,1,0,0,'general')]
        self.executor.new_plan(plan)
        orders(self.executor,plan,units,1)
        orders(self.executor,plan,units,3)
        self.assertEqual(self.executor.reflexes.overrides['hunters'].task,'withdraw')
        plan=hunt(reflexes=[reflex]);self.executor.new_plan(plan)
        self.assertNotIn(1,orders(self.executor,plan,units,4))  # the withdraw goes on; nothing new is sent
        self.assertEqual(self.executor.reflexes.overrides['hunters'].task,'withdraw')

    def test_a_routing_target_general_is_chased(self):
        sent=orders(self.executor,hunt(),[unit(1,0,0,-60),unit(20,1,0,0,'general',action='routing',soldiers=4)],1)
        self.assertEqual((sent[1].cmd,sent[1].target,sent[1].run),('attack',20,True))

    def test_a_routing_ordinary_target_is_still_dropped(self):
        sent=orders(self.executor,hunt(),[unit(1,0,0,-60,action='running'),unit(20,1,0,0,'infantry',action='routing')],1)
        self.assertEqual(sent[1].cmd,'halt')


    def test_a_fleeing_target_is_headed_off_and_charged_when_close(self):
        plan=Plan(intent='kill',note='',groups=[GroupOrder(name='hunters',unit_ids=[1],task='attack',target_unit=20,run=True,
                  lookahead=[Lookahead(in_s=t,expect='hunting') for t in (2,5,10)])])
        self.executor.new_plan(plan)
        # The general runs east at 10 m/s along y=0, coming from the west; the hunter (10 m/s) is 100 m south.
        sent={}
        for k in range(3):
            sent.update(orders(self.executor,plan,[unit(1,0,0,-100+5*k),unit(20,1,-60+5*k,0,'general',action='moving')],0.5*k))
        self.assertEqual(sent[1].cmd,'move')
        self.assertGreater(sent[1].x,-40)  # ahead of him, not at his tail
        close=orders(self.executor,plan,[unit(1,0,40,-20),unit(20,1,50,0,'general',action='moving')],5.0)
        self.assertEqual((close[1].cmd,close[1].target),('attack',20))


if __name__=='__main__':unittest.main()
