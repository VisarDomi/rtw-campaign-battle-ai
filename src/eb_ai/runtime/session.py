"""One direct, bounded AI development game with read-only shared game assets.

No queue, workers, copied game installations or permanent services. Only the
prefix, preferences, saves, caches and logs are private writable files. The
original executable and all normal-game assets remain read-only in the game.
"""
from __future__ import annotations
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
import time
import uuid

from eb_ai.storage.receipt import atomic_json

from eb_ai.runtime.config import (
    bound_project_root,
    game_dir,
    host_script,
    package_root,
    production_prefix_dir,
    runtime_dir,
)

ROOT=bound_project_root()
GAME=game_dir()
BASE=runtime_dir()
PRODUCTION_PREFIX=production_prefix_dir()


@contextmanager
def _launch_claim(*,wait=False):
    """Serialize preparation with AI starts, releasing before a long play wait."""
    BASE.mkdir(parents=True,exist_ok=True)
    with (BASE/'launch.lock').open('a') as lock:
        deadline=time.monotonic()+15
        while True:
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:
                if not wait:raise
                if time.monotonic()>=deadline:raise RuntimeError('Another game launch is still preparing; refusing concurrent starts')
                time.sleep(.05)
        def release():fcntl.flock(lock,fcntl.LOCK_UN)
        try:yield release
        finally:release()


def normal_launch_claim():
    return _launch_claim(wait=True)


def manager(*args,check=True,timeout=10):
    return subprocess.run(['systemctl','--user',*args],check=check,capture_output=True,text=True,timeout=timeout)


def properties(unit):
    result=manager('show',unit,'--property=LoadState,InvocationID,ActiveState,SubState,ControlGroup,MainPID,Result,ExecMainStatus')
    return dict(line.split('=',1) for line in result.stdout.splitlines() if '=' in line)


def freeze_terminal(record,terminal):
    """Suspend only the exact private game after a verified terminal screen.

    systemd's cgroup freezer leaves the host and normal launch independent.
    systemd automatically thaws a frozen unit before stopping it, so ordinary
    exact-owner cleanup and the existing hard wall deadline still apply.
    """
    if record.get('scope')!='development' or record.get('boot',{}).get('id')!=boot_binding()['id'] or terminal.get('phase')!='observed':
        raise RuntimeError('Exact private current-boot terminal observation required for freezing')
    run=Path(record['run'])
    if run.resolve()!=run or not run.is_relative_to(BASE/'sessions'):raise RuntimeError('Terminal freeze receipt is outside the owned case')
    with _launch_claim():
        current=json.loads((BASE/'current.json').read_text());before=properties(record['unit'])
        if any(current.get(k)!=record.get(k) for k in ('unit','invocation','run')) or before.get('InvocationID')!=record['invocation'] or before.get('ActiveState')!='active' or not before.get('ControlGroup'):
            raise RuntimeError('Exact terminal game invocation is no longer active')
        receipt={'phase':'requesting','unit':record['unit'],'invocation':record['invocation'],
            'observed_terminal':terminal,'requested_at':time.time(),'normal_game_or_host_frozen':False}
        atomic_json(run/'terminal-freeze.json',receipt)
        manager('freeze',record['unit'],timeout=5)
        after=properties(record['unit']);state=manager('show',record['unit'],'--property=FreezerState','--value').stdout.strip()
        if state!='frozen' or any(after.get(k)!=before.get(k) for k in ('InvocationID','ControlGroup','ActiveState','MainPID')):
            raise RuntimeError('Exact terminal game freeze was not confirmed; cleanup remains required')
        receipt.update(phase='frozen',freezer_state=state,confirmed_at=time.time())
        atomic_json(run/'terminal-freeze.json',receipt)
        return receipt


def boot_binding():
    boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    started=int(next(line.split()[1] for line in Path('/proc/stat').read_text().splitlines() if line.startswith('btime ')))
    return {'id':boot_id,'started_unix':started}


def reconcile_reboot(record,game):
    """Close pre-boot work as interrupted; never restart or infer a test pass."""
    boot=boot_binding()
    if record.get('phase') not in ('starting','running'):return record
    old_id=record.get('boot',{}).get('id')
    previous_boot=old_id!=boot['id'] if old_id else record.get('created_at',time.time())<boot['started_unix']
    if not previous_boot:return record
    if game.get('LoadState')!='not-found' or game.get('MainPID')!='0':return record
    if record.get('commander_unit'):
        commander=properties(record['commander_unit'])
        if commander.get('LoadState')!='not-found' or commander.get('MainPID')!='0':
            raise RuntimeError('A pre-boot commander binding still exists; cleanup ownership must be reconciled before another launch')
    run=Path(record['run'])
    if run.resolve()!=run.absolute() or not run.is_relative_to(BASE/'sessions'):
        raise RuntimeError('Interrupted session is outside the owned session directory')
    receipt={'phase':'interrupted-by-reboot','previous_boot':record.get('boot'),'current_boot':boot,
             'outcome':None,'cleanup_confirmed':True,'checked_at':time.time(),'automatic_restart':False}
    requests=list((run/'battle-logs').glob('side-*/commander/*/receipt.json'))+list((run/'campaign-controller').rglob('receipt.json'))
    for path in requests:
        value=json.loads(path.read_text())
        if value.get('phase')=='requesting':
            original=path.with_name('interrupted-request-original.json')
            if not original.exists():atomic_json(original,value)
            value.update(phase='interrupted-by-reboot',reconciliation=str(run/'reboot-reconciliation.json'))
            atomic_json(path,value)
    atomic_json(run/'reboot-reconciliation.json',receipt)
    for probe in run.glob('*probe.json'):
        value=json.loads(probe.read_text())
        if value.get('phase') not in ('starting','running'):continue
        original=probe.with_name(probe.stem+'-before-reboot.json')
        if not original.exists():atomic_json(original,value)
        value.update(phase='interrupted-by-reboot',cleanup_confirmed=True,
            reboot_receipt=str(run/'reboot-reconciliation.json'),pending_mutations_replayed=False)
        atomic_json(probe,value)
    campaign=run/'campaign-turn-qualification.json'
    if campaign.exists():
        value=json.loads(campaign.read_text())
        if value.get('phase') in ('starting','running'):
            original=run/'campaign-turn-qualification-before-reboot.json'
            if not original.exists():atomic_json(original,value)
            value.update(phase='interrupted-by-reboot',cleanup_confirmed=True,
                reboot_receipt=str(run/'reboot-reconciliation.json'),timing_complete=False,
                automatic_player_turns_disabled_after_test=True,pending_mutations_replayed=False)
            atomic_json(campaign,value)
    record.update(phase='interrupted-by-reboot',cleanup_confirmed=True,commander_cleanup_confirmed=True,
                  reboot_receipt=str(run/'reboot-reconciliation.json'))
    atomic_json(run/'session.json',record);atomic_json(BASE/'current.json',record)
    return record


def prepare_prefix():
    destination=BASE/'prefix'
    if destination.exists():
        if not (destination/'AI-PRIVATE-PREFIX.json').is_file():raise RuntimeError('Unknown private prefix')
        return destination
    stage=destination.with_name('prefix.'+uuid.uuid4().hex+'.pending')
    stage.mkdir(parents=True)
    for p in PRODUCTION_PREFIX.iterdir():
        if p.name in ('pfx','pfx.lock','creation_sync_guard'):continue
        target=stage/p.name
        if p.is_symlink():target.symlink_to(p.readlink())
        elif p.is_dir():shutil.copytree(p,target,symlinks=True)
        else:shutil.copy2(p,target)
    (stage/'pfx').symlink_to('.')
    atomic_json(stage/'AI-PRIVATE-PREFIX.json',{'v':1,'source':str(PRODUCTION_PREFIX),'copied_at':time.time(),'purpose':'EB battle AI only'})
    stage.rename(destination)
    return destination


def private_speed_up(preferences:Path,enabled:bool):
    """Set the game's own campaign speed-up in a private preferences copy."""
    text=preferences.read_text(encoding='latin-1');lines=text.splitlines()
    value='CAMPAIGN_MAP_SPEED_UP:'+('TRUE' if enabled else 'FALSE')
    found=[i for i,line in enumerate(lines) if line.startswith('CAMPAIGN_MAP_SPEED_UP:')]
    if len(found)!=1:raise RuntimeError('Private preferences lack one CAMPAIGN_MAP_SPEED_UP line: '+str(preferences))
    lines[found[0]]=value
    preferences.write_text('\n'.join(lines)+('\n' if text.endswith('\n') else ''),encoding='latin-1')


def private_campaign_map_speed(preferences:Path,speed:int):
    """Campaign-map movement speed in a private preferences copy. CAMPAIGN_MAP_GAME_SPEED is parsed into
    one byte (0xd2fc18 -> 0x1025060) that FUN_00455870 returns as the movement-animation multiplier; the
    console path accepts 1..255. Paths and outcomes are decided before the animation."""
    if not 1<=speed<=255:raise ValueError('Campaign map speed is 1..255')
    text=preferences.read_text(encoding='latin-1');lines=[l for l in text.splitlines() if not l.startswith('CAMPAIGN_MAP_GAME_SPEED:')]
    lines.append('CAMPAIGN_MAP_GAME_SPEED:'+str(speed))
    preferences.write_text('\n'.join(lines)+'\n',encoding='latin-1')


def private_no_battle_time_limit(preferences:Path):
    """Campaign battles without the native time limit, in a private preferences copy.
    NO_CAMPAIGN_BATTLE_TIME_LIMIT is a stock preferences key (parser 0xd2fc18 -> 0x275cd8c,
    copied into the battle settings at 0x423b30 +0x17); the user's file lacks it (limit on).
    A fought battle then ends by rout or withdrawal: the attacker's retreat rule
    (eb_ai/campaign_battle.py) replaces the clock."""
    text=preferences.read_text(encoding='latin-1');lines=[l for l in text.splitlines() if not l.startswith('NO_CAMPAIGN_BATTLE_TIME_LIMIT:')]
    lines.append('NO_CAMPAIGN_BATTLE_TIME_LIMIT:TRUE')
    preferences.write_text('\n'.join(lines)+'\n',encoding='latin-1')


def private_audio_off(preferences:Path):
    """No audio in an unattended private campaign: ENABLE_AUDIO is the game's own options-menu switch. Nobody
    listens to a model campaign, its Miles mixing and mp3 decoding took ~9% of the process's CPU (3.6% of the
    game thread; perf, cheap-perf-3r-v1), and a private run no longer sounds on the user's desktop."""
    text=preferences.read_text(encoding='latin-1');lines=[l for l in text.splitlines() if not l.startswith('ENABLE_AUDIO:')]
    lines.append('ENABLE_AUDIO:FALSE')
    preferences.write_text('\n'.join(lines)+'\n',encoding='latin-1')


PRIVATE_FRAME_CONFIG='d3d9.presentInterval = 0; dxgi.syncInterval = 0; d3d9.maxFrameRate = {fps}'
BATTLE_FPS=60
# The campaign map answers one bridge request per pumped frame (window
# messages), so a decision's state read and frame-paced animations run at the
# campaign frame rate. Only autoresolve campaigns use it: battle game time
# runs per frame, so a session that fights campaign battles stays at 60.
CAMPAIGN_FPS=480


def private_frame_config(existing:str|None,fps:int=BATTLE_FPS)->str:
    """A private game paces its frames on DXVK's own timer instead of the
    monitor's vblank. The battle simulation advances per frame, and with the
    monitor switched off (screen-off-guard after 30 idle minutes) vblank-paced
    presents slowed every private battle to 0.4x game time. The user's normal
    game keeps its settings."""
    return '; '.join(part for part in (existing,PRIVATE_FRAME_CONFIG.format(fps=fps)) if part)


def game_view(run,image,dll,*,mode='mp',setup=None,player=False,speed_up=None,no_battle_time_limit=False,campaign_map_speed=None,audio=True):
    """A small mount tree, with shared RO assets and private mutable branches."""
    args=['--tmpfs',str(GAME)]
    if mode not in ('sp','mp'):raise ValueError('Explicit SP or MP data required')
    sys.path.insert(0,str(ROOT/'scripts'))
    from mode import sources
    edu,menu,map_reset=sources(GAME,mode)
    overrides={'eb/data/export_descr_unit.txt':edu,'eb/data/menu/rome.lnt':menu}
    mutable_directories={'saves','preferences','logfiles','logs','temp'}
    mutable_files={'preferences.dat','preferences.xml','ebconfig.dat','ebconfig.xml','script.xml','RomeTW-ALX.dxvk-cache'}
    def add(origin,relative):
        target=GAME/relative
        key=relative.as_posix().casefold()
        if origin.is_symlink():raise RuntimeError('Unexpected shared game symlink: '+str(origin))
        if key in overrides:
            args.extend(['--ro-bind',str(overrides[key]),str(target)])
        elif player and origin.is_dir() and (key in ('eb/custom','eb/presets') or origin.name.casefold() in ('saves','preferences')):
            # Ordinary play writes genuine progress and settings. Development
            # runs continue to use independent copies through the branches below.
            args.extend(['--bind',str(origin),str(target)])
        elif origin.is_dir() and key in ('eb/custom','eb/presets','eb/data/world/maps/base'):
            private=run/'mutable'/relative;shutil.copytree(origin,private)
            if key=='eb/data/world/maps/base':shutil.copy2(map_reset,private/'map.rwm')
            if key=='eb/custom' and setup is not None:shutil.copy2(setup,private/'AI_field_test.cbt')
            if key=='eb/presets' and setup is not None:
                for name,faction in [('AI_fixed_seleucid.pst','romans_julii'),('AI_balanced_baktria.pst','romans_brutii')]:
                    source=Path(setup).parent/name
                    if source.is_file():
                        folder=private/faction;folder.mkdir(exist_ok=True);shutil.copy2(source,folder/name)
            args.extend(['--bind',str(private),str(target)])
        elif origin.is_dir() and origin.name.casefold() in mutable_directories:
            private=run/'mutable'/relative
            shutil.copytree(origin,private)
            if speed_up is not None and origin.name.casefold()=='preferences' and (private/'preferences.txt').is_file():
                private_speed_up(private/'preferences.txt',speed_up)
            if no_battle_time_limit and not player and origin.name.casefold()=='preferences' and (private/'preferences.txt').is_file():
                private_no_battle_time_limit(private/'preferences.txt')
            if campaign_map_speed is not None and not player and origin.name.casefold()=='preferences' and (private/'preferences.txt').is_file():
                private_campaign_map_speed(private/'preferences.txt',campaign_map_speed)
            if not audio and not player and origin.name.casefold()=='preferences' and (private/'preferences.txt').is_file():
                private_audio_off(private/'preferences.txt')
            args.extend(['--bind',str(private),str(target)])
        elif origin.is_file() and origin.name in mutable_files:
            if player:args.extend(['--bind',str(origin),str(target)])
            else:
                private=run/'mutable'/relative;private.parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(origin,private);private.chmod(0o600)
                args.extend(['--bind',str(private),str(target)])
        elif origin.is_dir() and key in ('eb','eb/data','eb/data/menu','eb/data/world','eb/data/world/maps','data','data/world','data/world/maps'):
            args.extend(['--dir',str(target)])
            for child in origin.iterdir():add(child,relative/child.name)
        elif origin.is_dir() and relative.as_posix() in ('EB/data/world/maps/battle','data/world/maps/battle'):
            private=run/'mutable'/relative
            shutil.copytree(origin,private)
            args.extend(['--bind',str(private),str(target)])
        else:args.extend(['--ro-bind',str(origin),str(target)])
    for p in GAME.iterdir():
        if p.name=='RomeTW-ALX.exe':args.extend(['--ro-bind',str(image),str(p)])
        else:add(p,Path(p.name))
    args.extend(['--ro-bind',str(dll),str(GAME/'eb_battle_ai.dll')])
    return args


def pythonpath_for(harness:Path)->str:
    """Return the importable Python source root for a live or frozen harness directory."""
    src=Path(harness)/'src'
    return str(src) if (src/'eb_ai').is_dir() else str(harness)


def _cached_campaign_artifact(cache_dir:Path,name:str,input_paths:list[Path],code_paths:list[Path],builder,*,compact:bool=False)->bytes:
    """Return exact serialized JSON bytes for a static EB campaign artifact, cached by input+code SHA-256."""
    digest=hashlib.sha256()
    digest.update(f'v1:{name}:compact={int(compact)}\n'.encode())
    for label,paths in (('in',input_paths),('code',code_paths)):
        for p in paths:
            p=Path(p)
            if p.is_file():
                digest.update(f'{label}:{p.name}:{hashlib.sha256(p.read_bytes()).hexdigest()}\n'.encode())
            else:
                digest.update(f'{label}:{p.name}:missing\n'.encode())
    key=digest.hexdigest()[:16]
    cache_dir.mkdir(parents=True,exist_ok=True)
    cached=cache_dir/f'{name}-{key}.json'
    if cached.is_file():
        return cached.read_bytes()
    atomic_json(cached,builder(),compact=compact)
    return cached.read_bytes()


def _write_pinned_artifact(target:Path,data:bytes)->str:
    target.parent.mkdir(parents=True,exist_ok=True)
    tmp=target.with_name(f'.{target.name}.{os.getpid()}.tmp')
    tmp.write_bytes(data)
    with tmp.open('rb') as stream:os.fsync(stream.fileno())
    os.replace(tmp,target)
    target.chmod(0o444)
    return hashlib.sha256(data).hexdigest()


def freeze_harness(run:Path):
    """Keep a running case independent from subsequent source edits."""
    source=package_root();target=run/'harness';target.mkdir()
    pins={}
    for rel_dir in ('src/eb_ai','src/rome_ai','tools'):
        src_dir=source/rel_dir
        if not src_dir.is_dir():continue
        for path in sorted(src_dir.rglob('*.py')):
            if '__pycache__' in path.parts:continue
            dest=target/path.relative_to(source);dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(path,dest);dest.chmod(0o444)
            pins[str(dest.relative_to(target))]=hashlib.sha256(dest.read_bytes()).hexdigest()
            with dest.open('rb') as stream:os.fsync(stream.fileno())
    src_asset=source/'tools/assets/main-menu-label.png'
    if src_asset.is_file():
        asset=target/'tools/assets/main-menu-label.png';asset.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(src_asset,asset);asset.chmod(0o444)
        pins[str(asset.relative_to(target))]=hashlib.sha256(asset.read_bytes()).hexdigest()
        with asset.open('rb') as stream:os.fsync(stream.fileno())
    for rel in ('docs/rules.md','docs/strategy.md','docs/UPSTREAM_LICENSE','LICENSE','upstream.json','pyproject.toml'):
        src_file=source/rel
        if not src_file.is_file():continue
        dest=target/rel;dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(src_file,dest);dest.chmod(0o444)
        pins[rel]=hashlib.sha256(dest.read_bytes()).hexdigest()
        with dest.open('rb') as stream:os.fsync(stream.fileno())
    binding=target/'runtime-binding.json'
    atomic_json(binding,{'v':1,'project_root':str(ROOT),'harness_source':str(target)})
    binding.chmod(0o444)
    pins[binding.name]=hashlib.sha256(binding.read_bytes()).hexdigest()
    atomic_json(target/'source-manifest.json',pins)
    return target


def _settle_idle_lease(record):
    lease=record.get('idle_lease')
    if not lease:return True
    if record.get('boot',{}).get('id')!=boot_binding()['id']:return True
    deadline=time.monotonic()+8;path=Path(lease['path'])
    while time.monotonic()<deadline:
        if path.exists():
            value=json.loads(path.read_text())
            if (value.get('unit'),value.get('invocation'),value.get('helper_pid'))!=(record['unit'],record['invocation'],lease['helper_pid']):
                raise RuntimeError('Desktop idle lease ownership differs')
            if value.get('phase')=='released' and (not value.get('cookie_acquired') or value.get('own_cookie_released') or value.get('connection_closed')):return True
        time.sleep(.05)
    raise RuntimeError('Owned desktop idle lease cleanup is not yet confirmed')


def _attach_idle_lease(record):
    run=Path(record['run']);source=host_script('game_idle_lease.py','EB_IDLE_LEASE_SCRIPT');path=run/'idle-lease.json'
    with (run/'idle-lease.log').open('ab') as log:
        process=subprocess.Popen(['/usr/bin/python3',str(source),'--session',str(run/'session.json'),
            '--seconds',str(record['seconds'])],stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,cwd=ROOT,start_new_session=True)
    record['idle_lease']={'path':str(path),'helper_pid':process.pid,'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest()}
    atomic_json(BASE/'current.json',record);atomic_json(run/'session.json',record)
    deadline=time.monotonic()+12
    try:
        while time.monotonic()<deadline:
            if path.exists():
                value=json.loads(path.read_text())
                if (value.get('unit'),value.get('invocation'),value.get('helper_pid'))!=(record['unit'],record['invocation'],process.pid):raise RuntimeError('Desktop idle lease startup ownership differs')
                if value.get('phase')=='active':return
                if value.get('phase')=='released':raise RuntimeError('Desktop idle lease failed: '+str(value.get('error')))
            if process.poll() is not None:raise RuntimeError('Desktop idle lease exited before startup proof')
            time.sleep(.05)
        raise RuntimeError('Desktop idle lease startup bound exhausted')
    except BaseException:
        manager('stop',record['unit'],timeout=35)
        try:process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.terminate();process.wait(timeout=5)
        record.update(phase='start_failed',cleanup_confirmed=properties(record['unit']).get('MainPID')=='0',idle_lease_cleanup_confirmed=True)
        atomic_json(BASE/'current.json',record);atomic_json(run/'session.json',record)
        raise


def start(image:Path,dll:Path,*,seconds:int|None,control:bool,port:int,raw:bool=False,mode:str='mp',setup:Path|None=None,spectator:bool=False,player:bool=False,campaign_observe:bool=False,speed_up:bool=True,hotseat_probe:int|None=None,campaign_factions:str|None=None,autoresolve_all:bool=False,campaign_battles:bool=False,battle_fps:int=BATTLE_FPS,battle_speed:int=1,test_human_turns:int=0,reject_player_family:bool=True,prepared_runtime:Path|None=None,campaign_map_speed:int|None=None):
    assets=None
    if prepared_runtime is not None:
        if player or not campaign_observe:raise ValueError('Prepared runtime qualification is private campaign only')
        prepared_runtime=prepared_runtime.resolve()
        if prepared_runtime.parent!=BASE/'runtime-assets':raise ValueError('Prepared runtime must be an owned published asset tree')
        from eb_ai.runtime.runtime_assets import verify
        assets=verify(prepared_runtime)
        if Path(assets['source'])!=Path.home()/'.local/share/umu/steamrt3/sniper_platform_3.0.20261007.263965':raise RuntimeError('Prepared runtime is not the pinned installed version')
    if campaign_observe and (player or mode!='sp' or spectator):raise ValueError('Campaign observer is for bounded private SP sessions only')
    if hotseat_probe is not None and (not campaign_observe or type(hotseat_probe) is not int or not 0<=hotseat_probe<20):raise ValueError('One-shot hotseat needs private SP observation and one playable faction ID')
    if campaign_factions is not None and (campaign_factions not in ('all-npc','all','native') or not campaign_observe or hotseat_probe is not None):raise ValueError('All-NPC or native-control campaigns need private SP observation and no one-shot target')
    if autoresolve_all and not campaign_observe:raise ValueError('All-battle autoresolve currently requires private campaign observation')
    # Campaign battles fought by model commanders (docs/campaign-battles.md): the bridge
    # may invoke the prebattle Fight choice and commands both sides of that battle.
    if campaign_battles and (not campaign_observe or campaign_factions not in ('all-npc','all')):raise ValueError('Campaign battles need a private model campaign')
    # Battle game time runs per frame: a campaign-battle session may run its battles faster (120 = up to 2x).
    # The native fast-forward (eb_ai/campaign_battle.py): 1 = 1x, 2 = 2x, 3 = 6x. A higher frame cap does not
    # speed battles up (measured 1.0x at 120 fps); it only stops slow frames from slowing them.
    if battle_speed not in (1,2,3) or (battle_speed!=1 and not campaign_battles):raise ValueError('Battle speed 2 or 3 is for campaign-battle sessions only')
    if type(battle_fps) is not int or not 30<=battle_fps<=240 or (battle_fps!=BATTLE_FPS and not campaign_battles):raise ValueError('A battle frame cap other than 60 is for campaign-battle sessions only')
    turn_limit=100 # rounds per episode; the 7200 s session bound is the real limit
    if type(test_human_turns) is not int or not 0<=test_human_turns<=turn_limit or (test_human_turns and (player or campaign_factions not in ('all-npc','all','native'))):raise ValueError('At most 100 explicit human test turns, in a private all-NPC or native-AI control case')
    if player:
        if seconds is not None or spectator or raw or setup is not None:raise ValueError('Player launch has no test bound, spectator authority or injected test fixture')
    elif type(seconds) is not int or not 15<=seconds<=(7200 if test_human_turns>3 else 3600):raise ValueError('Select a fixed session timeout: at most3600seconds, or7200 for longer explicit campaign rounds')
    if not 1<=port<=65535:raise ValueError('Invalid bridge port')
    if spectator and (not control or raw):raise ValueError('Spectator mode needs control and a validated full state')
    if not player:
        # Private games lease the shared GPU through gpu-hub with low priority (eb_ai/runtime/resource_lease.py): they do not
        # start while another lease is held, and only a stale lease of their own key may be reused.
        from eb_ai.runtime.resource_lease import require_free
        require_free(allow_own=True)
    BASE.mkdir(parents=True,exist_ok=True)
    with _launch_claim(wait=player):
        latest=BASE/'current.json'
        if latest.exists():
            previous=json.loads(latest.read_text());p=properties(previous['unit'])
            if p.get('MainPID')=='0' and previous.get('idle_lease'):_settle_idle_lease(previous)
            if p.get('ActiveState') in ('active','activating','deactivating'):
                if player and previous.get('scope','development')=='development':
                    # Stop under this one claim. No nested flock acquisition or
                    # gap in which a second development game can start.
                    cleaned=stop()
                    if cleaned.get('cleanup_confirmed') is not True:raise RuntimeError('Private game cleanup is not confirmed')
                else:raise RuntimeError('An AI game session is already active')
        # Do not interrupt a normal game or borrow its prefix.
        import sys
        sys.path.insert(0,str(ROOT/'scripts'))
        from core import game_processes
        if game_processes():raise RuntimeError('Close the existing normal game before starting an AI session')
        image=image.absolute();dll=dll.absolute()
        if setup is not None:
            setup=setup.absolute()
            from eb_ai.runtime.custom_setup import read_battle,normalize_ui_metadata
            header,_,_=read_battle(setup.read_bytes())
            if control and not raw:
                _,translation=normalize_ui_metadata(header)
                if translation is not None:
                    raise ValueError('Legacy custom-battle metadata is not admitted for control; generate or UI-resave a new canonical copy first')
        if not image.is_file() or not dll.is_file():raise ValueError('Build the exact bridge and prepared image first')
        metadata=dll.parent/'build.json'
        payload=json.loads(metadata.read_text()) if metadata.is_file() else {}
        automatic_script=(mode=='sp' and payload.get('sha256')==hashlib.sha256(dll.read_bytes()).hexdigest()
                          and 'eb_script.h' in payload.get('sources',{}))
        prefix=PRODUCTION_PREFIX if player else prepare_prefix()
        if not prefix.is_dir():raise RuntimeError('Configured player prefix is missing')
        before_backup=None
        if player:
            from save_backup import backup
            before_backup=str(backup(GAME))
        identifier=uuid.uuid4().hex
        run=BASE/'sessions'/identifier;run.mkdir(parents=True)
        harness=freeze_harness(run)
        (run/'tmp').mkdir();(run/'dxvk').mkdir()
        cache=BASE/'cache';cache.mkdir(exist_ok=True)
        unit='eb-ai-session-'+identifier+'.service'
        from proton import environment,PROTON
        env=environment(player and os.environ.get('EB_FPS_HUD','1')!='0')
        if not player:env['DXVK_CONFIG']=private_frame_config(env.get('DXVK_CONFIG'),CAMPAIGN_FPS if (campaign_observe or campaign_factions) and not campaign_battles else battle_fps)
        env.update(WINEPREFIX=str(prefix),EB_AI_ENABLE='1',EB_AI_CONTROL='1' if control else '0',
                   EB_AI_RAW_PROBE='1' if raw else '0',
                   EB_AI_SPECTATOR='1' if spectator else '0',
                   EB_AI_CAMPAIGN_OBSERVE='1' if campaign_observe else '0',
                   EB_AI_AUTOSTART_EB_SCRIPT='1' if automatic_script else '0',
                   EB_AI_LOG='Z:'+str(run/'native.log').replace('/','\\'),ROME_AI_PORT=str(port),
                   XDG_CACHE_HOME=str(cache),DXVK_LOG_PATH=str(run/'dxvk'),TMPDIR=str(run/'tmp'))
        env['WINEDEBUG']='-all,+seh'
        if hotseat_probe is not None:env['EB_AI_HOTSEAT_PROBE']=str(hotseat_probe)
        if campaign_factions is not None:env['EB_AI_CAMPAIGN_FACTIONS']=campaign_factions
        if autoresolve_all:env['EB_AI_CAMPAIGN_AUTORESOLVE_ALL']='1'
        if campaign_battles:env.update(EB_AI_CAMPAIGN_BATTLES='1',EB_AI_SPECTATOR='1',EB_AI_CONTROL='1')
        if test_human_turns:env['EB_AI_TEST_HUMAN_ENDS']=str(test_human_turns)
        if campaign_observe and reject_player_family:env['EB_AI_PLAYER_REJECT_FAMILY']='1'
        # A spectator custom fixture starts natively (custom_autostart.py), no menu input.
        if spectator and setup is not None:env['EB_AI_CUSTOM_BATTLE']='1'
        # Test knob (2026-12-15): shorten the game loop's per-frame Sleep(10) in any mode, battles included.
        if os.environ.get('EB_AI_SHORT_FRAME_SLEEP') in ('0','1') and not player:env['EB_AI_SHORT_FRAME_SLEEP']=os.environ['EB_AI_SHORT_FRAME_SLEEP']
        if os.environ.get('EB_AI_FAST_MAP_CLEAR') in ('0','1') and not player:env['EB_AI_FAST_MAP_CLEAR']=os.environ['EB_AI_FAST_MAP_CLEAR']
        if os.environ.get('EB_AI_WELD_CHECK') in ('0','1') and not player:env['EB_AI_WELD_CHECK']=os.environ['EB_AI_WELD_CHECK']
        keys={'HOME','USER','LOGNAME','PATH','LANG','LC_ALL','DISPLAY','XAUTHORITY','XDG_RUNTIME_DIR','DBUS_SESSION_BUS_ADDRESS',
              'WINEPREFIX','PROTONPATH','GAMEID','STORE','WINEDEBUG','WINEDLLOVERRIDES','UMU_HTTP_TIMEOUT','UMU_RUNTIME_UPDATE',
              'PROTON_DXVK_D3D8','DXVK_CONFIG','DXVK_LOG_PATH','DXVK_LOG_LEVEL','EB_AI_ENABLE','EB_AI_CONTROL','EB_AI_LOG',
              'ROME_AI_PORT','XDG_CACHE_HOME','TMPDIR','PULSE_SERVER','EB_AI_RAW_PROBE','EB_AI_SPECTATOR','EB_AI_CAMPAIGN_OBSERVE','EB_AI_HOTSEAT_PROBE','EB_AI_CAMPAIGN_FACTIONS','EB_AI_CAMPAIGN_AUTORESOLVE_ALL','EB_AI_TEST_HUMAN_ENDS','EB_AI_PLAYER_REJECT_FAMILY','EB_AI_AUTOSTART_EB_SCRIPT','EB_AI_CUSTOM_BATTLE','EB_AI_CAMPAIGN_BATTLES','EB_AI_SHORT_FRAME_SLEEP','EB_AI_FAST_MAP_CLEAR','EB_AI_WELD_CHECK',
              'MANGOHUD','MANGOHUD_CONFIGFILE','XDG_DATA_DIRS'}
        env={k:v for k,v in env.items() if k in keys}
        args=['/usr/bin/bwrap','--die-with-parent','--new-session','--unshare-ipc','--ro-bind','/','/',
              '--dev-bind','/dev','/dev','--proc','/proc','--bind',str(BASE),str(BASE),
              '--bind',str(run/'tmp'),'/tmp','--ro-bind','/tmp/.X11-unix','/tmp/.X11-unix',*game_view(run,image,dll,mode=mode,setup=setup,player=player,speed_up=None if player or not campaign_observe else speed_up,no_battle_time_limit=campaign_battles and not player,campaign_map_speed=None if player or not campaign_observe else campaign_map_speed,audio=player or spectator or not campaign_observe),
              '--clearenv']
        if player:args[args.index('--clearenv'):args.index('--clearenv')]=['--bind',str(prefix),str(prefix)]
        # pressure-vessel opens these lease files read/write even with runtime
        # updates disabled. Give it private empty locks; keep runtime payload RO.
        locks=run/'runtime-locks';locks.mkdir()
        shared_runtime=Path.home()/'.local/share/umu/steamrt3'
        # Pressure-vessel edits a temporary runtime copy for host libraries.
        # Its read-only source cannot hard-link into our writable bind mount,
        # so cold launches otherwise copy thousands of files to disk. Keep
        # exactly that stock preparation in an invocation-private bounded
        # tmpfs instead. It is also charged to the unchanged8GiB unit limit.
        if player:
            private_var=BASE/'steamrt-var';private_var.mkdir(exist_ok=True)
            args+=['--bind',str(private_var),str(shared_runtime/'var')]
        else:args+=['--size',str(3*1024**3),'--tmpfs',str(shared_runtime/'var')]
        if prepared_runtime is not None:
            original=(shared_runtime/'run').read_bytes()
            expected='64e7a21ba312af62618c9901a10bef006c055ccfe25666ff6d7239956fe0e325'
            if hashlib.sha256(original).hexdigest()!=expected:raise RuntimeError('Pinned runtime entrypoint changed')
            replacement=original.replace(b'export PRESSURE_VESSEL_COPY_RUNTIME=1\n',b'export PRESSURE_VESSEL_COPY_RUNTIME=0\n').replace(
                b'export PRESSURE_VESSEL_RUNTIME="${dir}"\n',('export PRESSURE_VESSEL_RUNTIME='+shlex.quote(str(prepared_runtime))+'\n').encode())
            private_entrypoint=run/'runtime-prepared-entrypoint';private_entrypoint.write_bytes(replacement);private_entrypoint.chmod(0o555)
            args+=['--ro-bind',str(prepared_runtime.parent),str(prepared_runtime.parent)]
            for name in ('run','run-in-sniper'):
                if hashlib.sha256((shared_runtime/name).read_bytes()).hexdigest()!=expected:raise RuntimeError('Pinned runtime suite entrypoints differ')
                args+=['--ro-bind',str(private_entrypoint),str(shared_runtime/name)]
            private_lease=locks/'prepared-runtime';private_lease.touch()
            args+=['--bind',str(private_lease),str(prepared_runtime/'files/.ref')]
            atomic_json(run/'prepared-runtime-binding.json',{'path':str(prepared_runtime),
                'source_manifest_sha256':assets['source_manifest_sha256'],'source_entrypoint_sha256':expected,
                'private_entrypoint_sha256':hashlib.sha256(replacement).hexdigest(),
                'installed_runtime_modified':False,'game_runtime_assets_read_only':True,'lease_and_overrides':'invocation-private'})
        for index,source in enumerate(sorted(shared_runtime.rglob('.ref'))):
            if source.is_relative_to(shared_runtime/'var'):continue
            private=locks/str(index);private.touch()
            args+=['--bind',str(private),str(source)]
        for key,value in env.items():args+=['--setenv',key,value]
        args+=['--chdir',str(GAME),'--','/usr/bin/python3',str(host_script('umu_entry.py','EB_UMU_ENTRY_SCRIPT')),
               str(GAME/'RomeTW-ALX.exe'),'-nm','-show_err','-noalexander','-mod:EB']
        # The external commander must read the same EDU selected inside EB.
        from mode import sources
        model_data=run/'commander-data';(model_data/'data').mkdir(parents=True)
        shutil.copy2(sources(GAME,mode)[0],model_data/'data/export_descr_unit.txt')
        from core import resolve
        shutil.copy2(resolve(GAME,'EB/data/text/expanded_bi.txt'),model_data/'data/expanded_bi.txt')
        objectives_pin=None;buildings_pin=None;rulebook_pin=None;recruitment_pin=None;map_pin=None;ancillaries_pin=None
        if campaign_observe:
            cache_dir=BASE/'campaign-data-cache'
            edb_path=resolve(GAME,'EB/data/export_descr_buildings.txt')
            traits_path=resolve(GAME,'EB/data/export_descr_character_traits.txt')
            anc_path=resolve(GAME,'EB/data/export_descr_ancillaries.txt')
            regions_path=resolve(GAME,'EB/data/world/maps/base/descr_regions.txt')
            from eb_ai.campaign import objectives as obj_mod, buildings as bld_mod, building_effects as beff_mod, ancillaries as anc_mod, rulebook as rb_mod, recruitment as rec_mod, map as map_mod, factions as fac_mod
            obj_bytes=_cached_campaign_artifact(
                cache_dir,'campaign-objectives',
                [traits_path,resolve(GAME,'EB/data/text/export_VnVs.txt'),resolve(GAME,'EB/data/scripts/show_me/EBBS_SCRIPT.TXT')],
                [Path(obj_mod.__file__)],
                lambda: obj_mod.load(GAME),
            )
            objectives_pin=_write_pinned_artifact(model_data/'data/campaign-objectives.json',obj_bytes)
            bld_bytes=_cached_campaign_artifact(
                cache_dir,'campaign-buildings',
                [edb_path,Path(beff_mod.SAMPLES)],
                [Path(bld_mod.__file__),Path(beff_mod.__file__)],
                lambda: {**bld_mod.extract(edb_path.read_bytes()),
                         'measured':{k:v['measured'] for k,v in beff_mod.summarize()['effects'].items() if v.get('measured')}},
            )
            buildings_pin=_write_pinned_artifact(model_data/'data/campaign-buildings.json',bld_bytes)
            ancillaries=model_data/'data/campaign-ancillaries.json'
            atomic_json(ancillaries,anc_mod.parse(anc_path.read_bytes().decode('latin-1')))
            ancillaries.chmod(0o444);ancillaries_pin=hashlib.sha256(ancillaries.read_bytes()).hexdigest()
            rb_bytes=_cached_campaign_artifact(
                cache_dir,'campaign-rulebook',
                [edb_path,traits_path,anc_path,resolve(GAME,'EB/data/export_descr_unit.txt'),
                 resolve(GAME,'EB/data/text/export_buildings.txt'),resolve(GAME,'EB/data/descr_sm_factions.txt'),
                 resolve(GAME,'EB/data/text/export_units.txt'),resolve(GAME,'EB/data/descr_character.txt')],
                [Path(rb_mod.__file__),Path(bld_mod.__file__),Path(fac_mod.__file__)],
                lambda: rb_mod.build(GAME),
            )
            rulebook_pin=_write_pinned_artifact(model_data/'data/campaign-rulebook.json',rb_bytes)
            rec_bytes=_cached_campaign_artifact(
                cache_dir,'campaign-recruitment',
                [edb_path,regions_path],
                [Path(rec_mod.__file__),Path(bld_mod.__file__)],
                lambda: rec_mod.build(edb_path.read_bytes(),regions_path.read_bytes()),
                compact=True,
            )
            recruitment_pin=_write_pinned_artifact(model_data/'data/campaign-recruitment.json',rec_bytes)
            campaign_map=model_data/'data/campaign-map.json'
            atomic_json(campaign_map,map_mod.rivers(resolve(GAME,'EB/data/world/maps/base/map_features.tga').read_bytes()),compact=True);campaign_map.chmod(0o444)
            map_pin=hashlib.sha256(campaign_map.read_bytes()).hexdigest()
        record={'v':1,'unit':unit,'run':str(run),'prefix':str(prefix),'seconds':seconds,'control':control,'raw':raw,'spectator':spectator,'port':port,
                'scope':'player' if player else 'development','project_root':str(ROOT),'game_root':str(GAME),
                'campaign_observe':campaign_observe,
                'automatic_ebscript':automatic_script,
                'campaign_objectives_sha256':objectives_pin,
                'campaign_buildings_sha256':buildings_pin,'campaign_ancillaries_sha256':ancillaries_pin,
                'campaign_rulebook_sha256':rulebook_pin,
                'campaign_recruitment_sha256':recruitment_pin,
                'campaign_map_sha256':map_pin,
                'hotseat_probe':hotseat_probe,
                'campaign_factions':campaign_factions,
                'autoresolve_all':autoresolve_all,'campaign_battles':campaign_battles,'battle_time_limit':not campaign_battles,'battle_fps':battle_fps,'battle_speed':battle_speed,
                'campaign_map_speed_up':None if player or not campaign_observe else speed_up,
                'campaign_map_game_speed':None if player or not campaign_observe else campaign_map_speed,
                'private_audio':player or spectator or not campaign_observe,
                'test_human_turns':test_human_turns,
                'reject_player_family':campaign_observe and reject_player_family,
                'before_player_backup':before_backup,
                'roster_mode':mode,'launcher_equivalent':'ebm' if mode=='mp' else 'eb','setup':str(setup) if setup else None,'model_data':str(model_data),
                'image':str(image),'dll':str(dll),'created_at':time.time(),'boot':boot_binding(),'game_assets':'shared read-only',
                'image_sha256':hashlib.sha256(image.read_bytes()).hexdigest(),'dll_sha256':hashlib.sha256(dll.read_bytes()).hexdigest(),
                'harness_source':str(harness),'prepared_runtime':str(prepared_runtime) if prepared_runtime else None,
                'normal_game_modified':False,'queue_used':False,'phase':'starting'}
        if player:
            # The supervisor remains outside bwrap so the game has no write
            # access to its backup destination. It snapshots progress on exit.
            launch_manifest={'project_root':str(ROOT),'game_root':str(GAME),'run':str(run),
                             'command':args,'before_backup':before_backup}
            atomic_json(run/'player-launch.json',launch_manifest)
            pin=hashlib.sha256((run/'player-launch.json').read_bytes()).hexdigest()
            args=['/usr/bin/env','PYTHONPATH='+pythonpath_for(harness),'/usr/bin/python3','-m','eb_ai.runtime.player_supervisor',
                  str(run/'player-launch.json'),pin]
        lease_reply=None
        if not player:
            from eb_ai.runtime.resource_lease import acquire_low
            purpose='EB AI private ' + ('model campaign' if campaign_observe else 'session') + ' ' + identifier
            try:
                lease_reply=acquire_low(purpose,'battle-ai private game')
            except BaseException as error:
                record.update(phase='start_failed',error='GPU low-priority lease not acquired: '+str(error))
                atomic_json(run/'session.json',record);raise
            lease=lease_reply.get('lease') or {}
            record['gpu_lease']={'key_id':lease.get('key'),'priority':lease.get('priority'),'purpose':purpose,
                                 'acquired_at':time.time(),'already_held':bool(lease_reply.get('already_held')),
                                 'default_owners_yield_seconds':lease_reply.get('default_owners_yield_seconds')}
        atomic_json(latest,record);atomic_json(run/'session.json',record)
        command=['systemd-run','--user','--quiet','--unit='+unit,'--description=EB AI session '+run.name,'--service-type=exec',
                 '--property=RuntimeMaxSec='+('infinity' if player else str(seconds)),'--property=TimeoutStopSec=30','--property=KillMode=control-group',
                 *([] if player else ['--property=MemoryMax=8G','--property=MemorySwapMax=0','--property=TasksMax=1024']),
                 '--property=CPUQuota=','--property=StandardOutput=append:'+str(run/'game.log'),
                 '--property=StandardError=append:'+str(run/'game.log'),*args]
        try:
            subprocess.run(command,check=True,timeout=15,capture_output=True,text=True)
            status=properties(unit);record.update(invocation=status['InvocationID'],phase='running',properties=status)
        except BaseException as error:
            record.update(phase='start_failed',error=str(error));atomic_json(latest,record);atomic_json(run/'session.json',record)
            if lease_reply is not None:
                from eb_ai.runtime.resource_lease import release_lease
                release_lease()
            raise
        atomic_json(latest,record);atomic_json(run/'session.json',record)
        if not player:
            # The low-priority lease is kept alive by a unit bound to the game and released when it stops.
            from eb_ai.runtime.resource_lease import attach_lease,attach,release_lease
            try:
                record['gpu_lease_unit']=attach_lease(record)
                atomic_json(latest,record);atomic_json(run/'session.json',record)
            except BaseException as error:
                subprocess.run(['systemctl','--user','stop',unit],check=False,timeout=60)
                release_lease()
                record.update(phase='start_failed',error='GPU lease keeper not started: '+str(error))
                atomic_json(latest,record);atomic_json(run/'session.json',record);raise
            # Stopped when the user's high-priority game or another holder takes the GPU; gpu-yield.json says why.
            try:record['gpu_yield_unit']=attach(record)
            except BaseException as error:
                # A private game that could not watch the GPU lease must not run: stop it and say why.
                subprocess.run(['systemctl','--user','stop',unit],check=False,timeout=60)
                keeper=record.get('gpu_lease_unit')
                if keeper:subprocess.run(['systemctl','--user','stop',keeper],check=False,timeout=30)
                release_lease()
                record.update(phase='start_failed',error='GPU yield watcher not started: '+str(error))
                atomic_json(latest,record);atomic_json(run/'session.json',record);raise
            atomic_json(latest,record);atomic_json(run/'session.json',record)
        if campaign_observe and not player:_attach_idle_lease(record)
        return record


def status():
    path=BASE/'current.json'
    if not path.exists():return {'active':False}
    record=json.loads(path.read_text());p=properties(record['unit'])
    record=reconcile_reboot(record,p)
    active=p.get('ActiveState') in ('active','activating','deactivating')
    script={'enabled':record.get('automatic_ebscript',False),'phase':'waiting-for-campaign' if active else 'stopped'}
    log=Path(record['run'])/'native.log'
    if script['enabled'] and active and log.is_file():
        with log.open('rb') as stream:
            stream.seek(max(0,log.stat().st_size-65536));lines=stream.read().decode(errors='replace').splitlines()
        for line in lines:
            if line.startswith('EBscript lifecycle reset '):script.update(phase='waiting-for-campaign',detail=line)
            elif line.startswith('EBscript scheduled '):script.update(phase='starting',detail=line)
            elif line.startswith('EBscript active '):script.update(phase='active',detail=line)
            elif line.startswith(('EBscript activation refused:','EBscript activation failed:','EBscript native reload reset failed;')) or line=='EBscript automatic activation unavailable; use manual Show Me How':
                script.update(phase='failed',detail=line,manual_activation_available=True)
    return {**record,'properties':p,'active':active,'background_script':script}


def play(image:Path|None,dll:Path|None,*,seconds:int,port:int,model:str,effort:str,mode:str='mp',setup:Path|None=None,spectator:bool=False,side_models:str|None=None,side_objectives:Path|None=None):
    import socket
    # Refuse an occupied port before starting any game or model process.
    with socket.socket() as check:
        check.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        check.bind(('127.0.0.1',port))
    if image is None or dll is None:
        qualified=json.loads((BASE/'qualified.json').read_text())
        image=image or Path(qualified['image']);dll=dll or Path(qualified['dll'])
        for path,key in ((image,'image_sha256'),(dll,'dll_sha256')):
            expected=qualified.get(key)
            if expected and hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
                raise RuntimeError('The qualified AI payload changed: '+str(path))
    if side_models:
        from eb_ai.transport.model_choice import side_models as parse
        parse(side_models)
        if not spectator:raise ValueError('Per-side models need a spectator game')
    if side_objectives is not None:
        from eb_ai.battle.battle_objective import BattleObjective
        if not spectator:raise ValueError('Per-side objectives need a spectator game')
        for objective in json.loads(Path(side_objectives).read_text()).values():BattleObjective.model_validate(objective)
    record=start(image,dll,seconds=seconds,control=True,port=port,mode=mode,setup=setup,spectator=spectator)
    return attach_commander(record,model=model,effort=effort,side_models=side_models,side_objectives=side_objectives)


def qualified_player_payload():
    admission=BASE/'player-qualified.json'
    if not admission.is_file():raise RuntimeError('Normal-player AI qualification is not complete; normal eb remains available')
    qualified=json.loads(admission.read_text())
    if qualified.get('scope')!='normal-player' or not all(qualified.get('checks',{}).get(key) is True
            for key in ('opponent_only','campaign_return','save_lifecycle','commander_fallback')):
        raise RuntimeError('Normal-player qualification is incomplete')
    for path,key in ((Path(qualified['image']),'image_sha256'),(Path(qualified['dll']),'dll_sha256')):
        if hashlib.sha256(path.read_bytes()).hexdigest()!=qualified[key]:
            raise RuntimeError('Normal-player AI payload changed: '+str(path))
    if hashlib.sha256((GAME/'RomeTW-ALX.exe').read_bytes()).hexdigest()!=qualified.get('production_executable_sha256'):
        raise RuntimeError('Installed executable changed; rebuild AI against the current accepted game before enabling it')
    return qualified


def play_player(*,mode='sp',port=7778,opponent_control=True,model=None,effort=None):
    """Normal saves/prefix, qualified payload, no development-game timeout.

    Publication of player-qualified.json follows private campaign round-trip
    and normal-launch lifecycle checks. The old small-battle prototype marker
    cannot authorize this path.
    """
    import socket
    current=status()
    if current.get('active') and current.get('scope')=='player':
        if current['properties'].get('InvocationID')!=current.get('invocation'):raise RuntimeError('Existing player game identity changed')
        if current.get('roster_mode')!=mode:raise RuntimeError('Exit the running game before switching campaign/custom rosters')
        sys.path.insert(0,str(ROOT/'scripts'));from window import focus
        focus(':0');return current
    qualified=qualified_player_payload()
    if not opponent_control and not qualified.get('checks',{}).get('automatic_ebscript'):
        raise RuntimeError('Automatic EBscript payload has not been qualified')
    image=Path(qualified['image']);dll=Path(qualified['dll'])
    with socket.socket() as check:
        check.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);check.bind(('127.0.0.1',port))
    # Keep the same native capability as an ordinary AI-enabled launch so
    # `eb ai on` can attach later in this process. Without a commander/socket
    # the bridge retains original controllers, exactly as after `eb ai off`.
    record=start(image,dll,seconds=None,control=True,port=port,mode=mode,player=True)
    attach_recorder(record)
    from eb_ai.transport.model_choice import BATTLE_MODEL,BATTLE_EFFORT
    chosen_model=model or BATTLE_MODEL
    chosen_effort=effort or BATTLE_EFFORT
    return attach_commander(record,model=chosen_model,effort=chosen_effort) if opponent_control else record


def attach_recorder(record):
    """Passive record of the player's campaign decisions (memory reads only).

    A separate unit that stops with the game. Any failure here leaves the
    game exactly as it was: recording is never a condition for playing.
    """
    try:
        settings=ROOT/'config/campaign-recorder.json'
        if settings.is_file() and json.loads(settings.read_text()).get('enabled') is False:return None
        if record.get('scope')!='player' or record.get('roster_mode')!='sp':return None
        harness=Path(record.get('harness_source',ROOT/'battle-ai'));tool=harness/'tools/record_campaign.py'
        if not tool.is_file():return None
        identifier=record['unit'].removeprefix('eb-ai-session-').removesuffix('.service')
        output=BASE/'recordings'/(time.strftime('%Y%m%d-%H%M%S')+'-'+identifier[:8]);output.mkdir(parents=True)
        session=output/'session.json';atomic_json(session,record)
        unit='eb-ai-recorder-'+identifier+'.service'
        subprocess.run(['systemd-run','--user','--quiet','--collect','--unit='+unit,'--service-type=exec',
            '--property=Requisite='+record['unit'],'--property=PartOf='+record['unit'],'--property=After='+record['unit'],
            '--property=TimeoutStopSec=10','--property=KillMode=control-group','--property=MemoryMax=512M','--property=TasksMax=16',
            '--property=Nice=10','--property=WorkingDirectory='+str(ROOT),'--property=StandardOutput=append:'+str(output/'recorder.log'),
            '--property=StandardError=append:'+str(output/'recorder.log'),'--setenv=PATH='+os.environ['PATH'],
            '/usr/bin/python3',str(tool),'--session',str(session),'--output',str(output)],check=True,timeout=15)
        return {'unit':unit,'output':str(output)}
    except Exception as error:
        try:(ROOT/'cache').mkdir(exist_ok=True);(ROOT/'cache/campaign-recorder-launch.log').write_text(type(error).__name__+': '+str(error)+'\n')
        except OSError:pass
        return None


def attach_commander(record,*,model:str,effort:str,side_models:str|None=None,side_objectives:Path|None=None):
    port=record['port'];seconds=record['seconds']
    game=properties(record['unit'])
    if game.get('ActiveState')!='active' or game.get('InvocationID')!=record['invocation']:
        raise RuntimeError('The exact AI game must already be active; it will not be restarted by the commander')
    if record.get('commander_unit'):
        old=properties(record['commander_unit'])
        if old.get('ActiveState') in ('active','activating','deactivating'):
            if old.get('InvocationID')!=record.get('commander_invocation'):raise RuntimeError('Existing commander identity changed')
            return record
        if old.get('MainPID')!='0' or old.get('ControlGroup'):
            raise RuntimeError('Previous commander cleanup is not confirmed')
    unit=record['unit'].replace('session-','commander-').removesuffix('.service')+'-'+uuid.uuid4().hex[:8]+'.service'
    run=Path(record['run']);logs=run/'battle-logs'
    harness=Path(record.get('harness_source',ROOT/'battle-ai'))
    if 'harness_source' in record:
        for name,pin in json.loads((harness/'source-manifest.json').read_text()).items():
            if hashlib.sha256((harness/name).read_bytes()).hexdigest()!=pin:
                raise RuntimeError('Frozen harness changed: '+name)
    entry=harness/'src/eb_ai/__main__.py' if (harness/'src/eb_ai/__main__.py').is_file() else harness/'eb_ai/__main__.py'
    if '--ready-file' not in entry.read_text():
        raise RuntimeError('Running game harness predates commander readiness; restart the game to enable AI')
    interpreter=BASE/'venv/bin/python'
    if not interpreter.is_file():raise RuntimeError('Declared battle AI Python runtime is missing')
    ready=run/('commander-ready-'+unit.removesuffix('.service')+'.json')
    command=['systemd-run','--user','--quiet','--unit='+unit,'--service-type=exec',
             '--property=Requisite='+record['unit'],'--property=PartOf='+record['unit'],'--property=Before='+record['unit'],
             '--property=RuntimeMaxSec='+('infinity' if seconds is None else str(seconds+30)),'--property=TimeoutStopSec=20',
             '--property=KillMode=control-group','--property=MemoryMax=1G','--property=MemorySwapMax=0','--property=TasksMax=256',
             '--property=WorkingDirectory='+str(ROOT),'--property=StandardOutput=append:'+str(run/'commander.log'),
             '--property=StandardError=append:'+str(run/'commander.log'),
             '--setenv=PATH='+os.environ['PATH'],'--setenv=PYTHONPATH='+pythonpath_for(harness),
             *(['--setenv=EB_AI_NO_FAILOVER='+os.environ['EB_AI_NO_FAILOVER']] if os.environ.get('EB_AI_NO_FAILOVER') else []),
             str(interpreter),'-m','eb_ai','serve','--backend','codex','--model',model,'--effort',effort,
             '--port',str(port),'--log-directory',str(logs),'--game-unit',record['unit'],'--game-invocation',record['invocation'],
             '--ready-file',str(ready),
             '--game-data',record.get('model_data',str(GAME/'EB'))]
    if record.get('spectator'):command+=['--spectator']
    if side_models:command+=['--side-models',side_models]
    if side_objectives is not None:command+=['--side-objectives',str(Path(side_objectives).absolute())]
    if record.get('spectator') and record.get('setup'):command+=['--custom-battle',record['setup']]
    try:
        subprocess.run(command,check=True,timeout=15,capture_output=True,text=True)
        state=properties(unit)
        identity=state.get('InvocationID');deadline=time.monotonic()+10
        while not ready.is_file():
            if state.get('ActiveState')!='active' or not int(state.get('MainPID','0')):raise RuntimeError('Commander exited before readiness; see '+str(run/'commander.log'))
            if time.monotonic()>=deadline:raise TimeoutError('Commander did not become ready')
            time.sleep(.1);state=properties(unit)
            if state.get('InvocationID')!=identity:raise RuntimeError('Commander identity changed during startup')
        proof=json.loads(ready.read_text());state=properties(unit)
        if (state.get('InvocationID')!=identity or state.get('ActiveState')!='active' or
            proof.get('pid')!=int(state.get('MainPID','0')) or proof.get('game_invocation')!=record['invocation'] or
            proof.get('game_unit')!=record['unit'] or proof.get('port')!=port or proof.get('phase')!='listening'):
            raise RuntimeError('Commander readiness does not match the exact game and process')
        if record.get('commander_unit'):
            previous={key:record[key] for key in ('commander_unit','commander_invocation')}
            record['previous_commanders']=record.get('previous_commanders',[])+[previous]
        record.update(commander_unit=unit,commander_invocation=state['InvocationID'],model=model,effort=effort,side_models=side_models,
                      commander_ready=str(ready),
                      commander_phase='active',commander_cleanup_confirmed=False,logs=str(logs),
                      save_scope='Normal player saves' if record.get('scope')=='player' else 'Private development copy; normal campaign saves are unchanged')
        atomic_json(BASE/'current.json',record);atomic_json(run/'session.json',record)
        return record
    except BaseException:
        if record.get('scope')=='player':
            # A failed commander must not close a player's live game. The
            # native bridge restores original AI after the socket closes.
            state=properties(unit)
            if state.get('ActiveState') in ('active','activating','deactivating'):
                manager('stop',unit,timeout=25)
            record.update(commander_error='Commander startup failed; game continues with original AI')
            atomic_json(BASE/'current.json',record);atomic_json(run/'session.json',record)
        else:stop()
        raise


def stop_commander():
    """Release native AI control while the real player's game keeps running."""
    record=status()
    if record.get('commander_unit'):
        p=properties(record['commander_unit'])
        if p.get('ActiveState') in ('active','activating','deactivating'):
            if p.get('InvocationID')!=record.get('commander_invocation'):
                raise RuntimeError('Commander invocation changed; refusing an unowned stop')
            manager('stop',record['commander_unit'],timeout=25)
        p=properties(record['commander_unit'])
        if p.get('MainPID')!='0' or p.get('ActiveState') in ('active','activating','deactivating'):
            raise RuntimeError('Commander cleanup is not confirmed')
        record.update(commander_cleanup_confirmed=True,commander_phase='disabled',native_fallback='on next game tick')
        atomic_json(BASE/'current.json',record);atomic_json(Path(record['run'])/'session.json',record)
    return record


def yield_to_normal_launch():
    """An explicit normal eb/ebm launch takes precedence over private tests."""
    record=status()
    if not record.get('active') or record.get('scope')=='player':return False
    if record.get('scope','development')!='development':
        raise RuntimeError('Unknown AI session scope; normal launch cannot assume cleanup ownership')
    result=stop()
    if result.get('cleanup_confirmed') is not True or result.get('properties',{}).get('MainPID')!='0':
        raise RuntimeError('Private AI cleanup must finish before normal play starts')
    return True


def stop(*,expected_unit=None,expected_invocation=None):
    record=status()
    if 'unit' not in record:return record
    if (expected_unit is not None and record.get('unit')!=expected_unit) or (expected_invocation is not None and record.get('invocation')!=expected_invocation):
        raise RuntimeError('Current session changed; refusing to stop a different game')
    if record['active']:
        if not record.get('invocation') or record['properties']['InvocationID']!=record['invocation']:raise RuntimeError('AI service invocation changed; refusing an unowned stop')
        manager('stop',record['unit'],timeout=35)
    p=properties(record['unit'])
    if p.get('ActiveState') in ('active','activating','deactivating') or p.get('MainPID')!='0':raise RuntimeError('AI game cleanup still pending')
    if record.get('commander_unit'):
        commander=properties(record['commander_unit'])
        if commander.get('ActiveState') in ('active','activating','deactivating'):
            if commander['InvocationID']!=record.get('commander_invocation'):raise RuntimeError('Commander invocation changed')
            manager('stop',record['commander_unit'],timeout=35)
        commander=properties(record['commander_unit'])
        if commander.get('ActiveState') in ('active','activating','deactivating') or commander.get('MainPID')!='0':raise RuntimeError('Commander cleanup still pending')
        record.update(commander_cleanup_confirmed=True,commander_phase='stopped')
    if record.get('idle_lease'):
        _settle_idle_lease(record);record['idle_lease_cleanup_confirmed']=True
    if record.get('gpu_lease_unit'):
        keeper=record['gpu_lease_unit']
        kp=properties(keeper)
        if kp.get('ActiveState') in ('active','activating','deactivating'):
            manager('stop',keeper,timeout=20);kp=properties(keeper)
        if kp.get('ActiveState') in ('active','activating','deactivating'):raise RuntimeError('GPU lease keeper cleanup still pending')
        record['gpu_lease_cleanup_confirmed']=True
    if record.get('gpu_lease'):
        from eb_ai.runtime.resource_lease import release_if_held
        record['gpu_lease_release']=release_if_held(record['gpu_lease'].get('key_id'))
    record.update(phase='stopped',active=False,properties=p,cleanup_confirmed=True)
    atomic_json(BASE/'current.json',record);atomic_json(Path(record['run'])/'session.json',record)
    return record
