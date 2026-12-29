import unittest

from eb_ai.campaign.advisor import waypoint
from eb_ai.campaign.map import river_set,rivers


def tga(rows):
    """Bottom-up uncompressed 24-bit TGA from top-first RGB rows."""
    height=len(rows);width=len(rows[0])
    header=bytes([0,0,2,0,0,0,0,0,0,0,0,0,width&255,width>>8,height&255,height>>8,24,0])
    body=b''.join(bytes([b,g,r]) for row in reversed(rows) for r,g,b in row)
    return header+body


class CampaignMapTests(unittest.TestCase):
    def test_rivers_use_game_coordinates_with_y_north(self):
        blue=(0,0,255);ford=(0,255,255);land=(0,0,0)
        packet=rivers(tga([[land,blue,land],[ford,land,land]]))
        self.assertEqual(river_set(packet),{(1,1)})
        self.assertEqual((packet['width'],packet['height']),(3,2))

    def test_waypoints_avoid_river_tiles(self):
        vision={'width':10,'height':10}
        step=waypoint((0,0),(9,0),vision,None,reach=3,blocked={(3,0)})
        self.assertNotEqual((step['x'],step['y']),(3,0))


if __name__=='__main__':unittest.main()
