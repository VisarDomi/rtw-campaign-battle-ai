"""Faction victory objectives from EB's leader traits and actual script tests."""
import hashlib
import re
from pathlib import Path


def decode(data):
    if data.startswith((b'\xff\xfe',b'\xfe\xff')):return data.decode('utf-16')
    try:return data.decode('utf-8-sig')
    except UnicodeDecodeError:return data.decode('cp1252')


def code(text):
    # Retain line positions while removing commented-out alternative rules.
    return '\n'.join('' if line.lstrip().startswith(';') else line.split(';',1)[0] for line in text.splitlines())


def extract(traits,localized,script):
    definitions={};assignments={};evaluators={};texts={}
    entries=list(re.finditer(r'^\s*\{([^}\r\n]+)\}[ \t]*',localized,re.M))
    for index,entry in enumerate(entries):
        value=localized[entry.end():entries[index+1].start() if index+1<len(entries) else len(localized)]
        texts[entry[1]]='\n'.join(line for line in value.splitlines() if not line.lstrip().startswith(('¬',';'))).strip().replace('\\n','\n')
    source=code(traits)
    for match in re.finditer(r'^Trait\s+(\w+VictoryConditions)\s*\n(.*?)(?=^Trait\s|^Trigger\s|\Z)',source,re.M|re.S):
        fields={key:re.findall(r'^\s*'+key+r'\s+(\w+)\s*$',match[2],re.M) for key in ('Description','EffectsDescription')}
        if any(len(values)!=1 for values in fields.values()):raise ValueError('Ambiguous victory trait: '+match[1])
        if any(values[0] not in texts for values in fields.values()):raise ValueError('Missing localized victory trait: '+match[1])
        definitions[match[1]]={'trait':match[1],'description':texts[fields['Description'][0]],
                             'effects_description':texts[fields['EffectsDescription'][0]]}
    for match in re.finditer(r'^Trigger\s+(\w+)\s*\n(.*?)(?=^Trigger\s|\Z)',source,re.M|re.S):
        body=match[2]
        if not re.search(r'WhenToTest\s+(?:CharacterTurnStart|BecomesFactionLeader)\b',body):continue
        affects=re.findall(r'^\s*Affects\s+(\w+VictoryConditions)\s+1\s+Chance\s+100\s*$',body,re.M)
        if not affects:continue
        factions=re.findall(r'\bFactionType\s+(\w+)',body)
        if len(affects)!=1 or len(factions)!=1 or affects[0] not in definitions:
            raise ValueError('Ambiguous leader victory assignment: '+match[1])
        faction=factions[0];trait=affects[0]
        if faction in assignments and assignments[faction]['trait']!=trait:
            raise ValueError('Conflicting leader victory assignments: '+faction)
        assignments.setdefault(faction,{'trait':trait,'triggers':[]})['triggers'].append(match[1])
    for match in re.finditer(r'^\s*monitor_event\s+([^\n]+)\n(.*?)^\s*end_monitor\s*$',code(script),re.M|re.S):
        victories=re.findall(r'^\s*console_command\s+victory\s+(\w+)\s*$',match[2],re.M)
        if not victories:continue
        factions=re.findall(r'\bFactionType\s+(\w+)',match[1])
        if len(victories)!=1 or factions!=victories or victories[0] in evaluators:
            raise ValueError('Ambiguous script victory evaluator: '+str(victories))
        faction=victories[0]
        conditions=[line.strip()[4:] for line in match[2].splitlines() if line.strip().startswith('and ')]
        conditions=[c for c in conditions if c!='CharacterIsLocal' and not re.search(r'\bI_CompareCounter\s+victory\b',c)]
        evaluators[faction]={'script_conditions':conditions,
            'required_settlements':re.findall(r'\bI_SettlementOwner\s+([\w-]+)\s*=\s*'+re.escape(faction)+r'\b',match[2]),
            'destroy_or_outlast':re.findall(r'\bI_NumberOfSettlements\s+(\w+)\s*=\s*0\b',match[2]),
            'required_leader_traits':re.findall(r'^and Trait\s+(\w+)\s*>\s*0\s*$',match[2],re.M)}
    if set(assignments)!=set(evaluators):raise ValueError('Trait assignments and active script victory evaluators differ')
    return {faction:{**definitions[assignment['trait']],**evaluators[faction],
            'assignment_triggers':assignment['triggers'],'grounding':'Mod definition; runtime leader traits and victory are not inferred.'}
        for faction,assignment in assignments.items()}


def load(game:Path):
    import sys
    from eb_ai.runtime.session import ROOT
    sys.path.insert(0,str(ROOT/'scripts'));from core import resolve
    paths={'traits':'EB/data/export_descr_character_traits.txt','text':'EB/data/text/export_VnVs.txt',
           'script':'EB/data/scripts/show_me/EBBS_SCRIPT.TXT'}
    data={key:resolve(game,path).read_bytes() for key,path in paths.items()}
    objectives=extract(*(decode(data[key]) for key in ('traits','text','script')))
    if len(objectives)!=20:raise ValueError('Expected all20 playable EB faction victory objectives')
    return {'v':1,'sources':{key:{'path':path,'sha256':hashlib.sha256(data[key]).hexdigest()} for key,path in paths.items()},
            'by_faction':objectives}
