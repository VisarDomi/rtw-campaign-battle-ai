"""Local full-battle recording and anomaly hints, without image uploads.

Alerts identify intervals to inspect. They do not infer drowning, kills, path
legality or a winner from missing units or from distance alone.
"""
import json
import math
import os
from pathlib import Path
import time


class BattleWatch:
    def __init__(self,directory):
        self.directory=Path(directory)
        self.stream=(self.directory/'battle-stream.jsonl').open('a')
        self.alerts=(self.directory/'battle-alerts.jsonl').open('a')
        self.previous=None;self.stationary={};self.warned=set();self.count=0;self.synced=0

    def record(self,message):
        self.stream.write(json.dumps({'received_at':time.time(),'message':message},allow_nan=False)+'\n')
        self.stream.flush();self.count+=1
        now=time.monotonic()
        if now-self.synced>=10:os.fsync(self.stream.fileno());self.synced=now
        if message.get('type')=='battle_start':
            self.previous=None;self.stationary={};self.warned=set()
        if message.get('type')=='state':self.state(message)

    def alert(self,kind,t,**fields):
        self.alerts.write(json.dumps({'kind':kind,'t':t,**fields})+'\n');self.alerts.flush()

    def state(self,message):
        old=self.previous;self.previous=message
        if old is None or message['t']<=old['t']:return
        dt=message['t']-old['t'];prior={u['id']:u for u in old['units']};current={u['id']:u for u in message['units']}
        for uid in prior.keys()-current.keys():
            self.alert('unit_disappeared',message['t'],unit=uid,last_soldiers=prior[uid]['soldiers'],
                       interpretation='not proof of death; inspect engine outcome and surrounding stream')
        for uid,u in current.items():
            p=prior.get(uid)
            if p:
                distance=math.hypot(u['x']-p['x'],u['y']-p['y'])
                if distance/dt>40:self.alert('position_jump',message['t'],unit=uid,metres=distance,dt=dt,
                                          previous_heading=p.get('heading'),heading=u.get('heading'),
                                          interpretation='engine formation reference point; turning/reforming may shift it without soldier teleportation')
                loss=p['soldiers']-u['soldiers']
                if loss>=max(10,p['max_soldiers']*.1):
                    enemies=[v for v in current.values() if v['alliance']!=u['alliance'] and v['soldiers']>0]
                    nearest=min((math.hypot(u['x']-v['x'],u['y']-v['y']) for v in enemies),default=None)
                    self.alert('sudden_loss',message['t'],unit=uid,lost=loss,nearest_enemy_m=nearest,
                               interpretation='cause unclassified; may include missiles, melee or terrain')
            anchor=self.stationary.get(uid)
            if u.get('action','idle') not in ('moving','running') or anchor is None or math.hypot(u['x']-anchor[1],u['y']-anchor[2])>=8:
                self.stationary[uid]=(message['t'],u['x'],u['y']);self.warned.discard(uid)
            elif message['t']-anchor[0]>=30 and uid not in self.warned:
                self.alert('moving_without_progress',message['t'],unit=uid,since=anchor[0],position=[u['x'],u['y']])
                self.warned.add(uid)

    def close(self):
        if self.stream.closed:return
        for stream in (self.stream,self.alerts):stream.flush();os.fsync(stream.fileno());stream.close()
