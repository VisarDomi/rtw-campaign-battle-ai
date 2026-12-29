#!/usr/bin/env python3
"""Create one fresh private playable-faction campaign; no strategy orders.

Normal game assets and genuine saves remain untouched. All input
is bound to the exact development game/window and a finite startup deadline.
"""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import time
from PIL import Image,ImageGrab

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'src'))
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import properties,ROOT
from eb_ai.campaign.state import snapshot
from eb_ai.campaign.script import snapshot as script_snapshot,UnstableScriptState
from eb_ai.campaign.factions import FACTIONS,frontend_point,require_fresh_faction
sys.path.insert(0,str(ROOT/'scripts'))
from core import resolve


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session',type=Path,required=True)
    parser.add_argument('--seconds',type=int,required=True)
    parser.add_argument('--faction',type=int,choices=range(20),default=0)
    args=parser.parse_args()
    if not 30<=args.seconds<=300:parser.error('Fixed30..300second startup bound required')
    r=json.loads(args.session.read_text());run=Path(r['run'])
    if r.get('scope')!='development' or r.get('roster_mode')!='sp':raise RuntimeError('Private SP only')
    receipt={'phase':'preparing-new-campaign','genuine_saves_written':False,'model_calls':0,
             'requested_faction':args.faction,'requested_code':FACTIONS[args.faction][0]}
    menu=resolve(Path(r['game_root']),'EB/data/menu/Rome.lnt')
    faction_point=frontend_point(menu.read_text(),args.faction)
    receipt.update(frontend_slot=args.faction+1,frontend_point=faction_point,
                   menu_sha256=hashlib.sha256(menu.read_bytes()).hexdigest())
    began=time.monotonic();acquired=False;window=None;native_pid=None;memory=None
    xlib=ctypes.CDLL('libX11.so.6');xtest=ctypes.CDLL('libXtst.so.6')
    xlib.XOpenDisplay.argtypes=[ctypes.c_char_p];xlib.XOpenDisplay.restype=ctypes.c_void_p
    xlib.XFlush.argtypes=[ctypes.c_void_p];xlib.XCloseDisplay.argtypes=[ctypes.c_void_p]
    xtest.XTestFakeMotionEvent.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_ulong]
    display=xlib.XOpenDisplay(b':0')
    def fence(acquire=False):
        nonlocal acquired,window,native_pid
        if time.monotonic()-began>=args.seconds:raise TimeoutError('Private campaign startup bound exhausted')
        p=properties(r['unit'])
        if p.get('InvocationID')!=r['invocation'] or p.get('ActiveState')!='active':raise RuntimeError('Exact private game ended')
        windows=[]
        for line in subprocess.check_output(['wmctrl','-lp'],text=True).splitlines():
            f=line.split(None,4)
            if len(f)==5 and f[4]=='Rome: Total War - Alexander' and p['ControlGroup'] in Path('/proc',f[2],'cgroup').read_text():windows.append((f[0],int(f[2])))
        if len(windows)!=1:
            if acquire:return False
            raise RuntimeError('Expected one owned game window')
        window,native_pid=windows[0];active=subprocess.check_output(['xdotool','getactivewindow'],text=True).strip()
        if int(active)!=int(window,16):
            name=subprocess.check_output(['xdotool','getactivewindow','getwindowname'],text=True).strip()
            if not acquire or (acquired and name!='Desktop'):raise RuntimeError('Focus changed; no further input')
            subprocess.run(['xdotool','windowactivate',window],check=True);return False
        acquired=True;return True
    def click(x,y):
        fence()
        if not display:raise RuntimeError('Owned display unavailable')
        # Inject absolute pointer input, rather than an XWarpPointer or a
        # campaign-relative delta. The legacy frontend uses physical pixels;
        # its relative sensitivity differs from the campaign cursor.
        xtest.XTestFakeMotionEvent(display,0,x,y,0);xlib.XFlush(display);time.sleep(.2)
        fence();subprocess.run(['xdotool','mousedown','1'],check=True)
        try:time.sleep(.2)
        finally:subprocess.run(['xdotool','mouseup','1'],check=True)
        time.sleep(1.25)
    ref=Image.open(Path(__file__).with_name('assets')/'main-menu-label.png').convert('RGB')
    def gold(c):return c[0]>185 and c[1]>145 and c[0]-c[2]>40
    mask=[(x,y) for y in range(165,191) for x in range(505,705) if gold(ref.getpixel((x-505,y-165)))]
    try:
        while True:
            time.sleep(.5)
            if not fence(acquire=True):continue
            im=ImageGrab.grab(xdisplay=':0')
            if im.size!=(3440,1440):raise RuntimeError('Unexpected display dimensions')
            im.thumbnail((1200,600))
            if sum(gold(im.getpixel(xy)) for xy in mask)/len(mask)>.85:break
        print('Campaign frontend ready',flush=True)
        # Standard SP frontend; the loaded native identity verifies selection.
        for xy in [(1720,510),(1720,395),faction_point,(2900,1385)]:click(*xy)
        memory=os.open('/proc/'+str(native_pid)+'/mem',os.O_RDONLY)
        while True:
            fence()
            mode=struct.unpack('<I',os.pread(memory,4,0x27421c4))[0];flags=struct.unpack('<I',os.pread(memory,4,0x27421e8))[0]
            # Campaign headers become populated before the loader finishes
            # filling the faction arrays. Wait for the actual map cursor first.
            if mode!=5 or not flags&0x40:time.sleep(.5);continue
            value=snapshot(lambda a,n:os.pread(memory,n,a))
            if value:break
            time.sleep(.5)
        if r.get('automatic_ebscript'):
            while True:
                fence()
                try:script=script_snapshot(lambda a,n:os.pread(memory,n,a))
                except UnstableScriptState:time.sleep(.1);continue
                if script['phase']=='active':break
                time.sleep(.1)
            receipt['background_script']=script
        # The private preferences carry the game's own campaign speed-up
        # (session record campaign_map_speed_up); no synthetic key press.
        require_fresh_faction(value,args.faction)
        receipt.update(phase='campaign-created',snapshot=value,native_pid=native_pid,space_presses_after_load=0,campaign_map_speed_up=r.get('campaign_map_speed_up'),cursor_mode=mode,cursor_flags=flags)
        print(json.dumps({'phase':receipt['phase'],'new_campaign':FACTIONS[args.faction][1],'turn':value['turn'],
            'current_faction':value['current_faction'],'receipt':str(run/'campaign-new-start.json')}),flush=True)
    except BaseException as error:
        receipt.update(phase='failed',error=type(error).__name__+': '+str(error));raise
    finally:
        if memory is not None:os.close(memory)
        if display:xlib.XCloseDisplay(display)
        receipt['elapsed_seconds']=time.monotonic()-began;atomic_json(run/'campaign-new-start.json',receipt)


if __name__=='__main__':main()
