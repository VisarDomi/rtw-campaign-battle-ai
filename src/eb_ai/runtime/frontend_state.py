"""Read-only frontend (menu) state from the game's own memory.

The frontend keeps its menus in a static manager at 0x275ce80 (menu_base.cpp,
filled by FUN_00d39468): a stack of layers (+0x18 array, +0x20 count), each
layer holding its page history (+0x10 array, +0x14 count), and one pending
page transition (+0x24 from, +0x28 to, byte +0x2c busy). A page is a 0x30-byte
layout record with its name inline at +8: MAIN_MENU, LOADING, NEW_GAME, ...

Callers pass `read(address, count)` over /proc/<pid>/mem. Nothing here sends
a bridge request, hooks the game window, takes a screenshot or moves input.
"""
import os
from pathlib import Path
import re
import struct
import subprocess

MANAGER=0x275ce80
CAMPAIGN_ROOT=0x27381f0
CURSOR_MODE=0x27421c4
CURSOR_FLAGS=0x27421e8
PAGE=re.compile(rb'[A-Z][A-Z0-9_]{0,47}')
GAME='RomeTW-ALX.exe'


class UnstableFrontendState(Exception):
    """A read raced the game; try again at the next poll."""


def frontend(read):
    def u32(address):
        value=read(address,4)
        if len(value)!=4:raise UnstableFrontendState('Short frontend memory read')
        return struct.unpack('<I',value)[0]
    def name(page):
        if not page:return None
        text=read(page+8,48).split(b'\0',1)[0]
        if not PAGE.fullmatch(text):raise UnstableFrontendState('Unqualified page name')
        return text.decode()
    root=u32(CAMPAIGN_ROOT);loaded=bool(root and u32(root))
    count=u32(MANAGER+0x20);layers=[]
    if count>8:raise UnstableFrontendState('Menu layer bound')
    stack=u32(MANAGER+0x18) if count else 0
    for index in range(count):
        layer=u32(stack+4*index);pages=u32(layer+0x14)
        if pages>32:raise UnstableFrontendState('Menu page bound')
        history=u32(layer+0x10) if pages else 0
        layers.append([name(u32(history+4*slot)) for slot in range(pages)])
    source=u32(MANAGER+0x24);target=u32(MANAGER+0x28);busy=read(MANAGER+0x2c,1)
    if len(busy)!=1:raise UnstableFrontendState('Short frontend memory read')
    return {'campaign_loaded':loaded,'layers':layers,'transition_from':name(source),'transition_to':name(target),
        'transition':bool(source or target or busy[0]),'cursor_mode':u32(CURSOR_MODE),'cursor_flags':u32(CURSOR_FLAGS)}


def main_menu_ready(state):
    """The main menu is the settled top page and no campaign is loaded."""
    return (state is not None and not state['campaign_loaded'] and not state['transition']
        and bool(state['layers']) and bool(state['layers'][-1]) and state['layers'][-1][-1]=='MAIN_MENU')


def game_pid(control_group):
    """The one game process inside the private unit's cgroup, without the window list."""
    if not control_group or not control_group.strip('/'):return None
    base=Path('/sys/fs/cgroup')/control_group.lstrip('/');found=set()
    for directory,_,files in os.walk(base):
        if 'cgroup.procs' not in files:continue
        for line in (Path(directory)/'cgroup.procs').read_text().split():
            try:
                if Path('/proc',line,'comm').read_text().strip()==GAME:found.add(int(line))
            except OSError:pass
    return found.pop() if len(found)==1 else None


def process_sample(pid):
    """Read-only process/thread state for startup stall diagnosis (no signals or ptrace)."""
    if not pid:return None
    out={'pid':pid}
    try:
        tail=Path(f'/proc/{pid}/stat').read_text().rsplit(')',1)[1].split()
        out.update(state=tail[0],cpu_ticks=int(tail[11])+int(tail[12]),threads=int(tail[17]),rss_pages=int(tail[21]))
    except (OSError,IndexError,ValueError):
        return {**out,'gone':True}
    tasks=[]
    try:
        for task in Path(f'/proc/{pid}/task').iterdir():
            try:
                name=(task/'comm').read_text().strip()
                tail=(task/'stat').read_text().rsplit(')',1)[1].split()
                wchan=(task/'wchan').read_text().strip()[:60] if (task/'wchan').exists() else ''
                tasks.append({'tid':int(task.name),'comm':name,'state':tail[0],
                              'cpu_ticks':int(tail[11])+int(tail[12]),'wchan':wchan})
            except (OSError,IndexError,ValueError):pass
    except OSError:pass
    out['tasks']=sorted(tasks,key=lambda t:t['cpu_ticks'],reverse=True)[:8]
    return out


def gpu_memory():
    """System-wide GPU memory/utilisation (diagnostic only; not a game metric)."""
    try:
        result=subprocess.run(['nvidia-smi','--query-gpu=memory.used,memory.total,utilization.gpu',
                               '--format=csv,noheader,nounits'],capture_output=True,text=True,timeout=3)
        if result.returncode==0:return [line.strip() for line in result.stdout.splitlines() if line.strip()]
    except (OSError,subprocess.SubprocessError):pass
    return None
