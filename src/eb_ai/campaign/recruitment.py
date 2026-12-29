"""Which units a building level would add in one settlement.

EB ties recruitment to the region through hidden resources: almost every
recruit line in export_descr_buildings.txt reads `requires factions { ... }
and hidden_resource ... and ...`, and DESCR_REGIONS.TXT lists each region's
resources. The table is built once per session and frozen with it; the
controller then attaches to each offered construction the units it would add
there that the city cannot recruit yet. Lines needing the Marian reforms or
any condition other than factions and hidden resources are left out, so the
table never promises a unit the game would refuse.
"""
import hashlib
import re

from eb_ai.campaign.buildings import block
from eb_ai.campaign.factions import FACTIONS
from eb_ai.campaign.rulebook import strip_comments

LINE=re.compile(r'(?m)^\s*recruit\s+"([^"]+)"\s+\d+\s+requires\s+factions\s*\{([^}]*)\}([^\r\n]*)')
CONDITION=re.compile(r'\s*and\s+hidden_resource\s+([A-Za-z0-9_]+)')


def recruit_lines(raw):
    """(chain, level index, unit, factions, hidden resources) for every plain recruit line; raw bytes."""
    text=strip_comments(raw);position=0
    while match:=re.search(r'(?m)^\s*building\s+([A-Za-z_][A-Za-z0-9_]*)\s*$',text[position:]):
        chain=match[1];start=position+match.end();body,position=block(text,text.find('{',start))
        levels=re.search(r'(?m)^\s*levels\s+([^\n{]+)',body)
        if not levels:continue
        order=levels[1].split();container,_=block(body,body.index('{',levels.end()));cursor=0
        while cursor<len(container):
            line_end=container.find('\n',cursor)
            if line_end<0:line_end=len(container)
            header=container[cursor:line_end].strip()
            if not header:cursor=line_end+1;continue
            definition,cursor=block(container,container.find('{',line_end))
            name=header.split()[0]
            if name not in order:continue
            for unit,factions,rest in LINE.findall(definition):
                hidden=CONDITION.findall(rest)
                if CONDITION.sub('',rest).strip():continue
                yield chain,order.index(name),unit,frozenset(t.strip() for t in factions.split(',') if t.strip()),frozenset(hidden)


def regions(raw):
    """Settlement name -> its region's resources, hidden ones included."""
    lines=[line.strip() for line in raw.splitlines() if line.strip() and not line.strip().startswith(';')]
    result={};index=0
    while index+5<len(lines):
        # region, settlement, culture, rebels, colour, resources, triumph, farming
        colour=lines[index+4].split()
        if len(colour)==3 and all(part.isdigit() for part in colour):
            result[lines[index+1]]=frozenset(part.strip() for part in lines[index+5].split(',') if part.strip())
            index+=8
        else:index+=1
    return result


def build(buildings_raw,regions_raw):
    """Both files as the installed bytes."""
    places=regions(regions_raw.decode('latin-1'));table={};playable={code for code,_ in FACTIONS}
    for chain,level,unit,factions,hidden in recruit_lines(buildings_raw):
        for settlement,resources in places.items():
            if hidden<=resources:
                for code in factions&playable:
                    units=table.setdefault(code,{}).setdefault(settlement,{}).setdefault(chain,{}).setdefault(str(level),[])
                    if unit not in units:units.append(unit)
    return {'v':1,'by_faction':table,'settlements':len(places),
        'source_sha256':{'buildings':hashlib.sha256(buildings_raw).hexdigest(),'regions':hashlib.sha256(regions_raw).hexdigest()}}


def adds(table,code,settlement,chain,level,current):
    """Units this building level offers here that the city's catalog lacks now."""
    if not table:return []
    offered=table['by_faction'].get(code,{}).get(settlement,{}).get(chain,{}).get(str(level),[])
    return [unit for unit in offered if unit not in current]
