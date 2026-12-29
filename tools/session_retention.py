#!/usr/bin/env python3
"""Private session retention for runtime/battle-ai/sessions (the user, 2026-12-15: "clean up after
yourself properly").

A session is kept when anything still points at it: its id or its run name appears in AGENTS.md, docs,
reports, config, the development state, campaign fixtures or replays; its game unit is still loaded; or it
is younger than --min-age-days. Everything else is a finished private test run whose evidence nobody
cites. Without --apply this only lists; with --apply it deletes those sessions and writes a receipt
(runtime/battle-ai/cleanup/<time>.json). The user's normal game, saves and prefixes are never under
runtime/battle-ai/sessions."""
import argparse
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
RUNTIME=ROOT/'runtime/battle-ai'
SESSIONS=RUNTIME/'sessions'
SESSION_ID=re.compile(r'\b[0-9a-f]{32}\b')
TEXT_SUFFIXES={'.md','.json','.sh','.txt','.jsonl','.py'}
CONTINUATION=['checkpoints','campaign-turn-qualification.json','session.json','campaign-start.json'] # what --continue reads
SCRATCH=['mutable','preserved-campaign-seeds','tmp','dxvk'] # per-run copies of game folders and seed saves, temp, shader cache


def size(path:Path)->int:
    total=0
    for folder,_,files in os.walk(path):
        for name in files:
            try:total+=os.lstat(os.path.join(folder,name)).st_size
            except OSError:pass
    return total


def reference_texts():
    """Everything that may name a session or a run: tracked docs and reports, config, AGENTS.md, and the
    runtime files outside the sessions themselves (development state, fixtures, replays)."""
    # Every top-level runtime JSON as well (player-qualified.json, plans, build outputs, run start files).
    index=lambda p:p.name.endswith(('-start.json','-metrics.json'))  # the run index itself, not evidence
    paths=[ROOT/'AGENTS.md',*(p for p in RUNTIME.glob('*.json') if not index(p)),*RUNTIME.glob('*.md'),*ROOT.glob('docs/**/*'),*ROOT.glob('reports/**/*'),*ROOT.glob('config/**/*'),
           *(RUNTIME/'campaign-fixtures').glob('**/*'),*(RUNTIME/'replays').glob('**/*')]
    for path in paths:
        if path.is_file() and path.suffix in TEXT_SUFFIXES and path.stat().st_size<64<<20:
            try:yield path,path.read_text(errors='replace')
            except OSError:continue


def runs_by_session()->dict[str,list[str]]:
    runs={}
    for start in RUNTIME.glob('*-start.json'):
        try:run=json.loads(start.read_text()).get('run') or ''
        except (OSError,ValueError):continue
        runs.setdefault(Path(run).name,[]).append(start.name[:-len('-start.json')])
    return runs


def loaded_sessions()->set[str]:
    try:out=subprocess.run(['systemctl','--user','list-units','--all','eb-ai-session-*','--no-legend','--plain'],capture_output=True,text=True,timeout=20).stdout
    except (OSError,subprocess.SubprocessError):return {'*'}  # unknown: keep everything
    return set(re.findall(r'eb-ai-session-([0-9a-f]{32})',out))


def classify(min_age_days:float):
    runs=runs_by_session();ids={};names={}
    all_names={name for values in runs.values() for name in values}
    for path,text in reference_texts():
        where=str(path.relative_to(ROOT))
        for match in set(SESSION_ID.findall(text)):ids.setdefault(match,set()).add(where)
        for name in all_names:
            if name in text:names.setdefault(name,set()).add(where)
    loaded=loaded_sessions();now=time.time();rows=[]
    for path in sorted(SESSIONS.iterdir()) if SESSIONS.is_dir() else []:
        if not path.is_dir() or not SESSION_ID.fullmatch(path.name):continue
        age=(now-path.stat().st_mtime)/86400
        run_names=runs.get(path.name,[])
        cited=sorted(ids.get(path.name,set())|{w for n in run_names for w in names.get(n,set())})
        reason=('game unit loaded' if path.name in loaded or '*' in loaded else
                'cited' if cited else
                'younger than '+str(min_age_days)+' d' if age<min_age_days else None)
        rows.append({'session':path.name,'runs':run_names,'age_days':round(age,1),'cited_by':cited[:6],'keep':reason})
    return rows


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--min-age-days',type=float,default=1.0,help='Keep sessions younger than this (default 1)')
    parser.add_argument('--apply',action='store_true',help='Delete the uncited, unloaded, older sessions')
    parser.add_argument('--trim-days',type=float,default=2.0,help='Finished cited sessions older than this lose their scratch folders (default 2)')
    args=parser.parse_args()
    rows=classify(args.min_age_days)
    drop=[r for r in rows if not r['keep']]
    for r in drop:r['gb']=round(size(SESSIONS/r['session'])/1e9,3)
    print(f"{len(rows)} sessions; {len(rows)-len(drop)} kept (cited, loaded or recent); {len(drop)} to remove, {sum(r['gb'] for r in drop):.1f} GB")
    if not args.apply:
        for r in drop[:20]:print(' would remove',r['session'],r['gb'],'GB',r['age_days'],'d',','.join(r['runs'])[:60])
    # Cited sessions keep their evidence (receipts, logs, turn files) and checkpoints (the seeds of any
    # continuation); their scratch copies of game folders and seed saves are only used during their own run
    # (a continuation copies the checkpoint into its new session).
    trimmed=[]
    for r in rows:
        if r['keep']!='cited' or r['age_days']<args.trim_days:continue
        freed=0
        for name in SCRATCH:
            folder=SESSIONS/r['session']/name
            if folder.is_dir() and not folder.is_symlink():
                freed+=size(folder)
                if args.apply:shutil.rmtree(folder)
        if freed:trimmed.append({'session':r['session'],'runs':r['runs'],'gb':round(freed/1e9,3)})
    print(f"{len(trimmed)} cited finished sessions {'trimmed' if args.apply else 'to trim'} of scratch folders, {sum(t['gb'] for t in trimmed):.1f} GB")
    if not args.apply:return
    removed=[]
    for r in drop:
        path=SESSIONS/r['session']
        if path.parent!=SESSIONS or not SESSION_ID.fullmatch(path.name):continue
        if any((path/'checkpoints').glob('*.sav')):
            # A stopped case can still be continued (run_campaign.py --continue reads its checkpoints and
            # run receipt): keep exactly those, remove the rest.
            for child in path.iterdir():
                if child.name in CONTINUATION:continue
                if child.is_dir() and not child.is_symlink():shutil.rmtree(child)
                else:child.unlink()
            r['kept_for_continuation']=CONTINUATION
        else:shutil.rmtree(path,ignore_errors=False)
        removed.append(r)
    if not removed and not trimmed:print('nothing to clean up');return
    receipt=RUNTIME/'cleanup'/(time.strftime('%Y%m%d-%H%M%S')+'.json');receipt.parent.mkdir(exist_ok=True)
    receipt.write_text(json.dumps({'removed':removed,'trimmed':trimmed,'scratch':SCRATCH,'kept':len(rows)-len(removed),'min_age_days':args.min_age_days,'trim_days':args.trim_days},indent=1))
    print(f"removed {len(removed)} sessions, {sum(r['gb'] for r in removed):.1f} GB; receipt {receipt}")


if __name__=='__main__':
    main()
