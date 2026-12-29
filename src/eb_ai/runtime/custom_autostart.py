"""Start the injected custom battle and end its deployment natively.

Replaces the old menu clicks (tools/start_custom.py). The commander reads
the game's own frontend state from memory (frontend_state.py); once the main
menu has settled it asks the bridge to load the exact private fixture and
raise the game's own "start custom battle" request. After the battle loads,
it presses the loading-complete screen's continue and then asks the bridge to press the deployment HUD's end_deployment button
natively. Nothing depends on the screen size, focus or input.
"""
import asyncio
import hashlib
import json
import os
import subprocess
import time
import uuid

from eb_ai.runtime.frontend_state import frontend,game_pid,main_menu_ready,UnstableFrontendState

MENU_SECONDS=240 # game launch to a settled main menu
END_DEPLOYMENT_SECONDS=90


def request(action,**fields):
    return json.dumps({'type':'campaign_request','request':uuid.uuid4().hex,'action':action,**fields},separators=(',',':'))+'\n'


def control_group(unit):
    result=subprocess.run(['systemctl','--user','show',unit,'--property=ControlGroup'],capture_output=True,text=True,check=True,timeout=5)
    return result.stdout.strip().partition('=')[2]


class CustomAutostart:
    def __init__(self,arena,setup,game_unit):
        self.arena=arena;self.setup=setup;self.game_unit=game_unit
        self.sha256=hashlib.sha256(setup.read_bytes()).hexdigest()
        self.receipt=arena.receipt.setdefault('autostart',{'phase':'waiting-menu','fixture_sha256':self.sha256})
        self.deployment_task=None;self.delay_sent_at=0.0

    def send(self,line):
        self.arena.wire.write(json.dumps({'sent_at':time.time(),'message':json.loads(line)})+'\n');self.arena.wire.flush()
        self.arena.writer.write(line.encode())

    async def start(self):
        began=time.monotonic();memory=None;settled=0
        try:
            while time.monotonic()-began<MENU_SECONDS:
                if memory is None:
                    pid=game_pid(control_group(self.game_unit))
                    if pid is not None:memory=os.open('/proc/'+str(pid)+'/mem',os.O_RDONLY)
                state=None
                if memory is not None:
                    try:state=frontend(lambda address,count:os.pread(memory,count,address))
                    except (UnstableFrontendState,OSError):state=None
                settled=settled+1 if main_menu_ready(state) else 0
                if settled>=4: # stable for ~2 s
                    self.receipt.update(phase='start-requested',menu_seconds=round(time.monotonic()-began,1));self.arena.save()
                    self.send(request('start_custom_battle',name='AI_field_test.cbt',sha256=self.sha256))
                    return
                await asyncio.sleep(.5)
            self.arena.fault('main menu did not settle for the native custom battle start')
        finally:
            if memory is not None:os.close(memory)

    def status(self,msg):
        # Delay phase (stage 2): the loading-complete screen waits for its
        # continue button; press it natively, retrying until the stage moves.
        if msg.get('stage')==2 and self.receipt.get('phase')=='start-invoked' and not self.receipt.get('delay_continued'):
            if time.monotonic()-self.delay_sent_at>=3:
                self.delay_sent_at=time.monotonic();self.send(request('continue_delay'))

    def battle_started(self):
        if self.deployment_task is None:self.deployment_task=asyncio.create_task(self.end_deployment())

    async def end_deployment(self):
        began=time.monotonic()
        await asyncio.sleep(3)
        while not self.receipt.get('deployment_ended') and time.monotonic()-began<END_DEPLOYMENT_SECONDS:
            self.send(request('end_deployment'))
            await asyncio.sleep(3)
        if not self.receipt.get('deployment_ended'):self.arena.fault('deployment could not be ended natively')

    def reply(self,msg):
        action=msg.get('action')
        if action=='start_custom_battle':
            self.receipt.update(start_reply=msg,phase='start-invoked' if msg.get('invoked') else 'start-refused')
            if not msg.get('invoked'):self.arena.fault('native custom battle start refused: '+str(msg.get('reason')))
        elif action=='continue_delay' and msg.get('invoked'):
            self.receipt.update(delay_continued=True,continue_delay_reply=msg)
        elif action=='end_deployment' and msg.get('invoked'):
            self.receipt.update(deployment_ended=True,end_deployment_reply=msg,phase='battle')
        self.arena.save()
