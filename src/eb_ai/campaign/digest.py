"""Player-equivalent turn awareness from the faction's own retained observations.

A human player sees the turn's messages and the map as last seen. The model
receives a digest of what changed for its own faction since its previous turn,
and each explored settlement's owner as last seen by this faction. Everything
comes from this faction's earlier native observations; nothing is revealed.
"""

ADJACENT_TILES=3 # an army this close to a settlement is next to it (campaign_ahead.py uses the same)


def observe(state):
    """Compact own-faction observation retained in faction memory."""
    cities={c['name']:{'x':c['x'],'y':c['y'],'garrison_units':c.get('garrison_units'),'under_siege':bool(c.get('under_siege')),
        'population':(c.get('economy') or {}).get('population')} for c in state.get('cities',[])}
    armies=[]
    for army in state.get('armies',[]):
        if (army.get('location') or {}).get('kind')=='city_garrison':continue
        armies.append({'commander':(army.get('commander') or {}).get('name'),'units':len(army.get('units',[])),
            'soldiers':sum(u.get('campaign_soldiers') or 0 for u in army.get('units',[])),'location':army.get('location')})
    owners={}
    for s in (state.get('fog_of_war') or {}).get('known_settlements',[]):
        if s.get('currently_visible') and s.get('current_owner') is not None:owners[s['name']]=s['current_owner']
    return {'turn':state.get('turn'),'money':state.get('money'),'cities':cities,'field_armies':armies,
        'units':sum(len(a.get('units',[])) for a in state.get('armies',[])),
        'soldiers':sum(u.get('campaign_soldiers') or 0 for a in state.get('armies',[]) for u in a.get('units',[])),
        'visible_owners':owners,'enemy_contacts':[{k:c.get(k) for k in ('kind','faction','x','y')} for c in state.get('visible_contacts',[])
            if c.get('kind') in ('army','city') and c.get('faction')!=state.get('faction')]}


def last_seen(previous,current_turn):
    """Merge last-seen owners: {name: {'owner', 'turn'}}."""
    merged=dict((previous or {}).get('last_seen_owners') or {})
    observation=(previous or {}).get('observation') or {}
    for name,owner in (observation.get('visible_owners') or {}).items():
        if observation.get('turn') is not None:merged[name]={'owner':owner,'turn':observation['turn']}
    return merged


def annotate_known_settlements(state,history,labels):
    """Add the last-seen owner to explored settlements that are not visible now."""
    for s in (state.get('fog_of_war') or {}).get('known_settlements',[]):
        if s.get('currently_visible'):continue
        seen=history.get(s['name'])
        if seen:
            s['last_seen_owner']=seen['owner'];s['last_seen_owner_name']=labels.get(seen['owner']);s['last_seen_turn']=seen['turn']


def since_last_turn(previous,state,labels):
    """What changed for this faction since its previous completed turn."""
    before=(previous or {}).get('observation')
    if not before:return {'available':False,'reason':'No retained observation from this faction\'s previous turn.'}
    now=observe(state);names=lambda d:set(d)
    lost=sorted(names(before['cities'])-names(now['cities']));gained=sorted(names(now['cities'])-names(before['cities']))
    besieged=sorted(n for n,c in now['cities'].items() if c['under_siege'] and not (before['cities'].get(n) or {}).get('under_siege'))
    relieved=sorted(n for n,c in now['cities'].items() if not c['under_siege'] and (before['cities'].get(n) or {}).get('under_siege'))
    owner_changes=[]
    for name,owner in now['visible_owners'].items():
        old=before.get('visible_owners',{}).get(name)
        if old is not None and old!=owner:owner_changes.append({'settlement':name,'from':labels.get(old,old),'to':labels.get(owner,owner)})
    old_contacts={(c['faction'],c['x'],c['y']) for c in before.get('enemy_contacts',[])}
    new_contacts=[{**c,'faction_name':labels.get(c['faction'],c['faction'])} for c in now['enemy_contacts'] if (c['faction'],c['x'],c['y']) not in old_contacts]
    near=[]
    for c in new_contacts:
        if c['kind']!='army':continue
        closest=min(((max(abs(c['x']-v['x']),abs(c['y']-v['y'])),n) for n,v in now['cities'].items()),default=None)
        if closest and closest[0]<=8:
            # The same faction's army already stood next to that city last turn (it shuffled a tile or two):
            # nothing new there for a plan made since (2026-12-14: one army near Korinthos discarded every plan).
            city=now['cities'][closest[1]]
            already=any(b.get('kind')=='army' and b['faction']==c['faction'] and max(abs(b['x']-city['x']),abs(b['y']-city['y']))<=ADJACENT_TILES
                        for b in before.get('enemy_contacts',[]))
            near.append({**c,'nearest_own_city':closest[1],'distance_tiles':closest[0],'already_next_to_it_last_turn':already})
    return {'available':True,'previous_turn':before['turn'],
        'treasury_change':None if before.get('money') is None or now.get('money') is None else now['money']-before['money'],
        'settlements_lost':lost,'settlements_gained':gained,'newly_besieged_own_settlements':besieged,'sieges_lifted':relieved,
        'own_units_change':now['units']-before['units'],'own_soldiers_change':now['soldiers']-before['soldiers'],
        'field_armies_before':len(before.get('field_armies',[])),'field_armies_now':len(now['field_armies']),
        'visible_ownership_changes':owner_changes,'new_enemy_armies_within_8_tiles_of_own_cities':near,
        'scope':'Derived only from this faction\'s own observations at the start of its previous and current turns; events outside its view stay unknown.'}
