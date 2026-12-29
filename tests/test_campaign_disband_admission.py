from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from eb_ai.campaign.controller import CampaignController


class DisbandCatalogAdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_unbound_fort_garrison_never_offers_an_unexecutable_disband(self):
        values={'cities':{'money':0,'cities':[]},
            'armies':{'city_garrisons_included':True,'armies':[{'identity':100,'id':0,
                'fort_garrison':True,'fort_x':5,'fort_y':5,'units':[{'identity':1,'type':'Infantry','campaign_soldiers':120}]}]},
            'characters':{'characters':[]},'nearby_targets':{'targets':[],'observation':'native cached visibility'}}
        async def rpc(context,kind,**arguments):
            if kind=='disband_options':raise AssertionError('Unqualified fort binding was quoted')
            return values[kind]
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={},disband_supported=True),Path(directory),turn_seconds=60)
            controller.rpc=rpc
            state,actions=await controller.catalog({'faction':7,'name':'carthage','turn':26},[],'',set())
            self.assertFalse(any(a['kind']=='disband' for a in actions.values()))
            self.assertEqual(state['observation_coverage']['units'],1)
