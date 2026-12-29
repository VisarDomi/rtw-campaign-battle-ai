"""Compact, source-grounded building effects; native quotes remain authoritative."""
import hashlib
import re


def block(text,start):
    if text[start]!='{':raise ValueError('Building block needs an opening brace')
    depth=0;quoted=False;escaped=False
    for index in range(start,len(text)):
        char=text[index]
        if escaped:escaped=False;continue
        if char=='\\' and quoted:escaped=True;continue
        if char=='"':quoted=not quoted;continue
        if quoted:continue
        if char=='{':depth+=1
        elif char=='}':
            depth-=1
            if depth==0:return text[start+1:index],index+1
    raise ValueError('Unclosed building definition')


def extract(raw):
    # Semicolons inside quoted unit names are data, not comments.
    text=re.sub(r'"(?:\\.|[^"\\])*"|;[^\n]*',
        lambda match:'' if match[0].startswith(';') else match[0],raw.decode('latin-1'))
    result={};position=0
    while match:=re.search(r'(?m)^\s*building\s+([A-Za-z_][A-Za-z0-9_]*)\s*$',text[position:]):
        name=match[1];header_end=position+match.end();opening=text.find('{',header_end)
        body,position=block(text,opening)
        levels=re.search(r'(?m)^\s*levels\s+([^\n{]+)',body)
        if not levels:raise ValueError('Building has no ordered levels: '+name)
        ordered=levels[1].split();definitions=[]
        # Level definitions are the direct children of the block after the
        # levels line. A level name also appears inside another level's
        # upgrades list, so searching for its first line-start occurrence
        # reads a sibling's body for every branching chain.
        container,_=block(body,body.index('{',levels.end()));cursor=0;parsed={}
        while cursor<len(container):
            line_end=container.find('\n',cursor)
            if line_end<0:line_end=len(container)
            header=container[cursor:line_end].strip()
            if not header:cursor=line_end+1;continue
            opening=container.find('{',line_end)
            if opening<0 or container[line_end:opening].strip():raise ValueError('Missing level body: '+name+'/'+header.split()[0])
            definition,cursor=block(container,opening)
            level,_,requirements=header.partition(' ')
            if level in parsed:raise ValueError('Duplicate building level: '+name+'/'+level)
            parsed[level]=(requirements,definition)
        for rank,level in enumerate(ordered):
            if level not in parsed:raise ValueError('Missing building level: '+name+'/'+level)
            requirements,definition=parsed[level]
            effects={}
            for kind in ('capability','faction_capability'):
                field=re.search(r'(?m)^\s*'+kind+r'\s*$',definition)
                if field:
                    content,_=block(definition,definition.find('{',field.end()))
                    effects[kind]=[' '.join(line.split()) for line in content.splitlines()
                        if line.strip() and not re.match(r'^\s*(?:recruit|recruit_pool|agent)\b',line)]
            values={}
            for key in ('cost','construction','settlement_min'):
                found=re.search(r'(?m)^\s*'+key+r'\s+(\w+)',definition)
                if found:values[key]=int(found[1]) if found[1].isdigit() else found[1]
            upgrades=re.search(r'(?m)^\s*upgrades\s*$',definition)
            if upgrades:
                content,_=block(definition,definition.find('{',upgrades.end()))
                values['upgrades']=content.split()
            definitions.append({'level':rank,'name':level,'requirements':' '.join(requirements.split()),**values,**effects})
        if name in result:raise ValueError('Duplicate building type: '+name)
        result[name]=definitions
    if not result:raise ValueError('No building definitions found')
    return {'source_sha256':hashlib.sha256(raw).hexdigest(),'buildings':result,
        'scope':'Base level definitions and conditional effects, not guaranteed marginal income. Recruitment is supplied by native catalogs. Actual native eligibility, prices and cached city projections take priority.'}


def relevant(packet,cities):
    wanted={}
    for city in cities:
        for value in [*(city.get('buildings') or []),*(city.get('build_catalog') or [])]:
            name=value.get('type');rank=value.get('level')
            if name in packet['buildings'] and type(rank)is int and 0<=rank<len(packet['buildings'][name]):
                wanted[(name,rank)]={'type':name,**packet['buildings'][name][rank]}
                measured=(packet.get('measured') or {}).get(f'{name} {rank}')
                if measured:wanted[(name,rank)]['measured_in_earlier_campaigns']=measured
    return {'scope':packet['scope'],'levels':list(wanted.values())}
