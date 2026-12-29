"""Alexander's EB faction IDs and standard campaign frontend slots.

The grid order is an admission hypothesis for new starts, not a successful
campaign fixture. The loaded native faction ID/name must always verify it.
"""
import re


FACTIONS = (
    ('romans_julii', 'Arche Seleukeia'), ('romans_brutii', 'Baktria'),
    ('romans_scipii', 'Hayasdan'), ('saba', "As'Sab'yn wal'Jau"),
    ('macedon', 'Makedonia'), ('egypt', 'Safot Softim biQarthadast'),
    ('seleucid', 'Senatus Populusque Romanus'), ('carthage', 'Pontos'),
    ('parthia', 'Pahlava'), ('pontus', 'Saka Rauka'), ('gauls', 'Aedui'),
    ('germans', 'Swêboz'), ('britons', 'Casse'), ('armenia', 'Sauromatae'),
    ('dacia', 'Getai'), ('greek_cities', 'Koinon Hellenon'),
    ('numidia', 'Ptolemaioi'), ('scythia', 'Arverni'),
    ('spain', 'Lusotana'), ('thrace', 'Epeiros'),
)


def frontend_point(menu, faction):
    """Read the actual installed menu rectangle; never invent grid spacing."""
    if type(faction) is not int or not 0 <= faction < len(FACTIONS):
        raise ValueError('One playable engine faction ID0..19 is required')
    page = menu.split('<lpage>ImpCam_choose_faction_v2', 1)[1].split('</lpage>', 1)[0]
    pieces = re.findall(r'<UI piece>([^\r\n]+)(.*?)</UI piece>', page, re.S)
    buttons = {name:body for name, body in pieces if name.startswith('CFP_symbol48_')}
    if len(buttons) != len(FACTIONS):
        raise ValueError('Installed campaign faction grid differs from the20-slot binding')
    body = buttons['CFP_symbol48_'+str(faction+1)]
    if '<identifier>UIP_SELECT_FACTION_BUTTON</identifier>' not in body:
        raise ValueError('Faction slot is not a native selection button')
    x, y, width, height = (int(re.search('<'+tag+'>([0-9]+)', body)[1])
                           for tag in ('x', 'y', 'width', 'height'))
    if not (0 <= x < x+width <= 1024 and 0 <= y < y+height <= 768):
        raise ValueError('Faction button rectangle exceeds the bound frontend')
    # The existing qualified frontend is2560x1440 at x440 on a3440x1440 display.
    return round(440+(x+width/2)*2.5), round((y+height/2)*1.875)


def require_fresh_faction(snapshot, faction):
    code, _ = FACTIONS[faction]
    matches = [f for f in snapshot['factions'] if f['id'] == faction]
    if (snapshot['current_faction'] != faction or snapshot['turn'] != 0 or
            len(matches) != 1 or matches[0]['name'] != code or
            not matches[0]['player_controlled']):
        raise RuntimeError('Fresh campaign does not match the requested native player faction')
    return matches[0]
