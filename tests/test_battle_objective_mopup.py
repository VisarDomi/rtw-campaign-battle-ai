import unittest
from types import SimpleNamespace
from eb_ai.battle.battle_objective import status,BattleObjective


def unit(i,alliance,men,x,y,category='infantry',action='idle'):
    return SimpleNamespace(id=i,alliance=alliance,soldiers=men,max_soldiers=men,x=x,y=y,category=category,action=action,on_field=True,ammo=None)


class MopUpTests(unittest.TestCase):
    def test_a_nearly_beaten_enemy_is_listed_with_the_nearest_own_unit(self):
        state=SimpleNamespace(t=2000,units=[unit(1,0,200,0,0),unit(2,0,180,100,0,'cavalry'),unit(14,1,2,250,90),unit(15,1,9,248,92)])
        start={1:(200,0),2:(180,0),14:(300,1),15:(300,1)}
        text=status(BattleObjective(goal='decisive_win'),start,state,0)
        self.assertIn('nearly beaten',text);self.assertIn('#14 infantry 2 men',text);self.assertIn('your nearest #2',text)

    def test_an_even_fight_gets_no_mop_up_line(self):
        state=SimpleNamespace(t=2000,units=[unit(1,0,200,0,0),unit(14,1,250,250,90)])
        self.assertNotIn('nearly beaten',status(BattleObjective(goal='decisive_win'),{1:(200,0),14:(300,1)},state,0))


if __name__=='__main__':unittest.main()
