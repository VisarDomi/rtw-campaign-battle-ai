import asyncio
import unittest

from eb_ai.campaign.controller import CampaignController


class DemolitionQuoteCacheTests(unittest.TestCase):
    def setUp(self):
        self.controller=object.__new__(CampaignController);self.controller.demolition_quotes={};self.calls=[]
        async def rpc(context,action,**arguments):
            self.calls.append((context['turn'],arguments['city']));return {'options':[],'turn':context['turn']}
        self.controller.rpc=rpc

    def read(self,turn,buildings):
        city={'id':3,'identity':77,'buildings':buildings}
        return asyncio.run(self.controller.demolition_options({'faction':1,'turn':turn},city))

    def test_quotes_are_reread_only_when_buildings_change_or_they_age(self):
        self.read(5,[{'type':'market','level':0}]);self.read(5,[{'type':'market','level':0}]);self.read(7,[{'type':'market','level':0}])
        self.assertEqual(len(self.calls),1)
        self.read(7,[{'type':'market','level':1}])
        self.assertEqual(len(self.calls),2)
        self.read(11,[{'type':'market','level':1}])
        self.assertEqual(len(self.calls),3)


if __name__=='__main__':unittest.main()
