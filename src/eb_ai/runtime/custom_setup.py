"""Read/write the local Alexander army preset and custom-battle containers.

The outer scenario settings are retained from a real game-written template.
Army objects are decoded completely; opaque outer fields are never guessed.
Unit indices are bound to the exact ordered EDU type list in the manifest.
"""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import struct

ARMY_MAGIC=0x0ade3412
UNIT_MAGIC=0x126179ab
from eb_ai.runtime.config import game_dir
GAME=game_dir()


@dataclass(frozen=True)
class Unit:
    index:int
    experience:int=0
    armour:int=0
    weapon:int=0


@dataclass(frozen=True)
class Army:
    faction:int
    human:int
    team:int
    budget:int
    unknown:int
    flag:int
    units:tuple[Unit,...]


def read_army(data:bytes,offset:int)->tuple[Army,int]:
    if offset<0 or offset+29>len(data):raise ValueError('Truncated army header')
    magic,faction,human,team,budget,unknown,flag,count=struct.unpack_from('<6IBI',data,offset)
    if magic!=ARMY_MAGIC or count>20 or faction>21 or human not in (0,1) or team>7:
        raise ValueError('Unknown army header')
    cursor=offset+29;units=[]
    for _ in range(count):
        if cursor+11>len(data):raise ValueError('Truncated unit')
        marker,index,experience,armour,weapon=struct.unpack_from('<IIBBB',data,cursor)
        if marker!=UNIT_MAGIC:raise ValueError('Unknown unit record')
        units.append(Unit(index,experience,armour,weapon));cursor+=11
    return Army(faction,human,team,budget,unknown,flag,tuple(units)),cursor


def write_army(army:Army)->bytes:
    if len(army.units)>20 or not 0<=army.faction<=21 or army.human not in (0,1) or not 0<=army.team<8:
        raise ValueError('Invalid army')
    output=bytearray(struct.pack('<6IBI',ARMY_MAGIC,army.faction,army.human,army.team,army.budget,army.unknown,army.flag,len(army.units)))
    for unit in army.units:
        output+=struct.pack('<IIBBB',UNIT_MAGIC,unit.index,unit.experience,unit.armour,unit.weapon)
    return bytes(output)


def read_preset(data:bytes)->Army:
    if not data.startswith(b'\0\0'):raise ValueError('Unsupported preset prefix')
    army,end=read_army(data,2)
    if end!=len(data):raise ValueError('Unknown preset tail')
    return army


def write_preset(army:Army)->bytes:return b'\0\0'+write_army(army)


def read_battle(data:bytes)->tuple[bytes,tuple[Army,...],bytes]:
    # This layout is the observed game-written version3; refuse other layouts.
    if len(data)<91 or struct.unpack_from('<I',data,0)[0]!=3 or struct.unpack_from('<I',data,71)[0]!=8:
        raise ValueError('Unsupported custom-battle version')
    length=struct.unpack_from('<H',data,75)[0];first=77+2*length+2
    if data[first-2:first]!=b'\0\0':raise ValueError('Unterminated battle label')
    cursor=first;armies=[]
    for _ in range(8):
        army,cursor=read_army(data,cursor);armies.append(army)
    return data[:first],tuple(armies),data[cursor:]


def write_battle(header:bytes,armies:tuple[Army,...],footer:bytes)->bytes:
    if len(armies)!=8:raise ValueError('Exactly eight saved slots are required')
    result=header+b''.join(write_army(a) for a in armies)+footer
    if read_battle(result)!=(header,armies,footer):raise RuntimeError('Custom-battle readback differs')
    return result


def _resolve_ci(root:Path,relative:str)->Path:
    path=Path(root)
    for part in Path(str(relative).replace('\\','/')).parts:
        if part in ('','.'):continue
        if part=='..':raise ValueError('Parent traversal is not an installation path')
        matches=[p for p in path.iterdir() if p.name.casefold()==part.casefold()] if path.is_dir() else []
        if len(matches)>1:raise ValueError(f'Ambiguous Windows path: {path / part}')
        path=matches[0] if matches else path/part
    return path


def _parse_edu_records(path:Path,key:str='type')->dict:
    result,current={},None
    for number,raw in enumerate(Path(path).read_bytes().decode('cp1252').splitlines(),1):
        line=raw.split(';',1)[0].strip()
        if not line:continue
        field,*rest=line.split(None,1)
        value=' '.join(rest[0].split()) if rest else ''
        if field.casefold()==key.casefold():
            current=value
            if current in result:raise ValueError(f'Duplicate {key} {current!r} at {path}:{number}')
            result[current]={'_line':number}
        elif current is not None:
            result[current].setdefault(field,[]).append(value)
    return result


def load_units(game=GAME,mode='mp'):
    edu=_resolve_ci(game,f'EB/{mode} game edu backup/export_descr_unit.txt')
    return edu,list(_parse_edu_records(edu).items())


def native_pool(units,faction):
    return [(i,name,u) for i,(name,u) in enumerate(units)
        if faction in [v.strip() for line in u.get('ownership',[]) for v in line.split(',')]
        and 'no_custom' not in ','.join(u.get('attributes',[]))]


def cost(unit):return int(unit['stat_cost'][0].split(',')[-1])


def normalize_ui_metadata(header:bytes):
    """Use the metadata written by this Alexander build's custom-battle UI.

    Legacy user saves have zeros at61..64/66. The game's Save Custom Battle
    writes ffffffff with byte66 either0 (observed city/fort saves) or1
    (observed field/river saves). Preserve both game-written variants. The
    legacy field template is translated to the observed field variant only.
    All other scenario settings and army bytes remain untouched.
    Offset61 is the defending team (setup +0x48, read by 0x620bec; 0x626a14
    turns it into each side's defender bit): 0xffffffff = none, 0..7 = that
    team defends; the game's own saves use 0 and 1 for field battles.
    """
    value=(struct.unpack_from('<I',header,61)[0],header[66])
    if (value[0]==0xffffffff or value[0]<8) and value[1] in (0,1) and value!=(0,0):return header,None
    if value!=(0,0):raise ValueError('Unknown custom-battle UI metadata; save a fresh copy through the game')
    result=bytearray(header);struct.pack_into('<I',result,61,0xffffffff);result[66]=1
    return bytes(result),{'source':'game-written AI_RIVER_UI custom-battle save',
                         'source_sha256':'c42f867e36add3b513662cff2ee540e051bfd0d064e3de4b6545760d12f949e7',
                         'changed_byte_offsets':[61,62,63,64,66],'scenario_and_armies_preserved':True}


def relocate(template:Path,output:Path,location:str,game=GAME):
    """Change only known world-coordinate scalars using EB's named locations."""
    import re
    from eb_ai.storage.receipt import atomic_json
    locations=game/'EB/data/custom_locations.txt';text=locations.read_text()
    candidates=[]
    for match in re.finditer(r'custom_location\s+([^\r\n]+)\s*\{([^}]+)\}',text):
        if match.group(1).strip()==location:
            coords=re.search(r'\blocation\s+(\d+)\s+(\d+)',match.group(2))
            if coords:candidates.append(tuple(map(int,coords.groups())))
    if len(candidates)!=1:raise ValueError('Select one exact EB custom location: '+location)
    source=template.read_bytes();header,armies,footer=read_battle(source)
    if any(u.experience or u.armour or u.weapon for a in armies for u in a.units):
        raise ValueError('Map harness fixtures require zero-upgrade armies')
    header,normalization=normalize_ui_metadata(header)
    header=bytearray(header);struct.pack_into('<II',header,8,*candidates[0])
    battle=write_battle(bytes(header),armies,footer)
    allowed=set(range(8,16))|({61,62,63,64,66} if normalization else set())
    if any(x!=y and i not in allowed for i,(x,y) in enumerate(zip(source,battle))):raise RuntimeError('Relocation changed unapproved bytes')
    output=output.absolute();output.mkdir(parents=True,exist_ok=False)
    target=output/'AI_field_test.cbt'
    for path,data in ((target,battle),(output/'AI_fixed_seleucid.pst',write_preset(armies[0])),
                      (output/'AI_balanced_baktria.pst',write_preset(armies[1]))):
        with path.open('xb') as stream:stream.write(data);stream.flush();__import__('os').fsync(stream.fileno())
    result={'template':str(template),'template_sha256':hashlib.sha256(source).hexdigest(),
            'location_source':str(locations),'location_source_sha256':hashlib.sha256(locations.read_bytes()).hexdigest(),
            'location':location,'coordinates':candidates[0],'sha256':hashlib.sha256(battle).hexdigest(),
            'only_changed_fields':'world x/y at byte offsets8/12 and declared UI normalization if needed',
            'ui_normalization':normalization,'armies_byte_identical':True,'actual_map_qualified':False,'output':str(output)}
    atomic_json(output/'manifest.json',result)
    return result


def generate(template:Path,output:Path,game=GAME):
    from eb_ai.storage.receipt import atomic_json
    output=output.absolute();output.mkdir(parents=True,exist_ok=False)
    source=template.read_bytes();header,old,footer=read_battle(source)
    if write_battle(header,old,footer)!=source:raise RuntimeError('Template roundtrip differs')
    header,normalization=normalize_ui_metadata(header)
    edu,units=load_units(game,'mp');index={name:i for i,(name,u) in enumerate(units)}
    roster=[('hellenistic cavalry generals bodyguard 2',1,40),('greek infantry hypaspistai',8,120),
        ('greek infantry pheraspidai',4,120),('hellenistic missile cretan archers merc',4,160),
        ('hellenistic cavalry successor hetairoi',2,100)]
    selected=[]
    for name,n,huge in roster:
        base=int(units[index[name]][1]['soldier'][0].split(',')[1]);assert base*4==huge,(name,base,huge)
        selected += [Unit(index[name])]*n
    total=sum(cost(units[u.index][1]) for u in selected)
    # Hand-selected combined arms, not a cost-search result: a pike line,
    # swordsmen/reserve, javelin support, bows, mobile and shock cavalry, and
    # one intrinsically armoured elephant unit as requested by the user.
    opponent=[('hellenistic cavalry baktrian bodyguard',1),
        ('greek infantry kleruchoi hoplitai',4),('eastern missile parasupattyasreni',2),
        ('greek infantry pheraspidai',2),('eastern missile indian longbowmen',4),
        ('hellenistic cavalry hippeis baktrioi',1),('hellenistic cavalry hellenikoi kataphraktoi',1),
        ('indian elephant armored',1)]
    legal={i for i,name,u in native_pool(units,'romans_brutii')}
    other=[]
    for name,n in opponent:
        if index[name] not in legal:raise ValueError('Not available to Baktria in the ebm roster: '+name)
        other += [Unit(index[name])]*n
    other_cost=sum(cost(units[u.index][1]) for u in other)
    if not .9*total<=other_cost<=1.1*total:raise ValueError('Hand-selected opponent is outside the ten-percent budget')
    budget=60000
    left=Army(0,1,0,budget,0,0,tuple(selected))
    right=Army(1,0,1,budget,0,0,tuple(other))
    slots=[left,right]+[Army(21,0,i,budget,0,0,()) for i in range(2,8)]
    # This scalar is the global Mna value in the observed version3 template.
    header=bytearray(header);struct.pack_into('<I',header,67,budget);header=bytes(header)
    battle=write_battle(header,tuple(slots),footer)
    for filename,data in [('AI_field_test.cbt',battle),('AI_fixed_seleucid.pst',write_preset(left)),('AI_balanced_baktria.pst',write_preset(right))]:
        p=output/filename
        with p.open('xb') as f:f.write(data);f.flush();__import__('os').fsync(f.fileno())
    def describe(a):
        rows=[]
        for item in a.units:
            name,u=units[item.index];rows.append({'index':item.index,'type':name,'huge_soldiers':int(u['soldier'][0].split(',')[1])*4,
                'custom_cost':cost(u),'experience':item.experience,'armour_upgrade':item.armour,'weapon_upgrade':item.weapon})
        return {'engine_faction':a.faction,'units':rows,'slots':len(rows),'soldiers':sum(r['huge_soldiers'] for r in rows),'cost':sum(r['custom_cost'] for r in rows)}
    report={'template':str(template),'template_sha256':hashlib.sha256(source).hexdigest(),'roster_mode':'mp (ebm)',
        'ui_normalization':normalization,
        'edu_sha256':hashlib.sha256(edu.read_bytes()).hexdigest(),'type_order_sha256':hashlib.sha256('\n'.join(n for n,u in units).encode()).hexdigest(),
        'fixed':describe(left),'opponent':describe(right),'terrain_preserved_from_saved_battle':True,
        'opponent_hand_selected':True,'cost_tolerance_percent':10,'opponent_cost_difference_percent':100*(other_cost/total-1),
        'opponent_design':'4 pikes, 2 swordsmen, 2 elite peltasts, 4 longbowmen, medium cavalry, cataphracts, general and one armoured elephant unit',
        'ui_load_verified':False,'battle_spawn_verified':False,'output':str(output)}
    atomic_json(output/'manifest.json',report)
    return report


def with_defender(template:Path,output:Path,team:int):
    """Copy a fixture directory with one team defending (offset61) and the
    other attacking, as campaign battles always have; armies and every other
    byte unchanged."""
    import shutil
    if not 0<=team<=1:raise ValueError('Team 0 or 1 defends')
    source=Path(template).parent;output=Path(output)
    output.mkdir(parents=True,exist_ok=False)
    for item in source.iterdir():
        if item.is_file():shutil.copy2(item,output/item.name)
    data=bytearray((source/'AI_field_test.cbt').read_bytes())
    header,_,_=read_battle(bytes(data))
    if struct.unpack_from('<I',header,61)[0]!=0xffffffff:raise ValueError('Template already has a defender')
    struct.pack_into('<I',data,61,team)
    (output/'AI_field_test.cbt').write_bytes(bytes(data))
    read_battle(bytes(data));normalize_ui_metadata(read_battle(bytes(data))[0])
    return {'output':str(output/'AI_field_test.cbt'),'defending_team':team,'changed_byte_offsets':[61,62,63,64]}
