"""Own the normal AI game's lifetime and back up genuine progress on exit.

The game child runs in the existing read-only asset namespace. This small parent
stays outside it and never restores a save or changes the game installation.
"""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from eb_ai.storage.receipt import atomic_json


def supervise(manifest_path,pin):
    manifest_path=Path(manifest_path);data=manifest_path.read_bytes()
    if hashlib.sha256(data).hexdigest()!=pin:raise RuntimeError('Player launch manifest changed')
    manifest=json.loads(data);project=Path(manifest['project_root']);game=Path(manifest['game_root']);run=Path(manifest['run'])
    if not run.is_relative_to(project/'runtime/battle-ai/sessions') or manifest_path.parent!=run:
        raise RuntimeError('Player session path is not bound to the project')
    command=manifest['command']
    if not command or command[0]!='/usr/bin/bwrap' or not all(isinstance(x,str) for x in command):
        raise RuntimeError('Expected the declared game namespace command')
    receipt={'phase':'starting','started_at':time.time(),'before_backup':manifest.get('before_backup')}
    atomic_json(run/'player-lifecycle.json',receipt)
    child=None
    def stop(signum,frame):
        receipt['stop_signal']=signum
        if child is not None and child.poll() is None:child.terminate()
    old={sig:signal.signal(sig,stop) for sig in (signal.SIGTERM,signal.SIGINT)}
    try:
        if 'stop_signal' in receipt:raise InterruptedError('Player launch was stopped before game creation')
        child=subprocess.Popen(command,cwd=game,start_new_session=True)
        if 'stop_signal' in receipt:child.terminate()
        receipt.update(phase='playing',child_pid=child.pid);atomic_json(run/'player-lifecycle.json',receipt)
        receipt['exit_code']=child.wait()
    finally:
        if child is not None and child.poll() is None:
            child.terminate()
            try:child.wait(timeout=10)
            except subprocess.TimeoutExpired:child.kill();child.wait(timeout=5)
        sys.path.insert(0,str(project/'scripts'))
        try:
            from save_backup import backup
            receipt['after_backup']=str(backup(game))
            receipt['phase']='stopped-and-backed-up'
        except Exception as error:
            receipt.update(phase='stopped-backup-failed',backup_error=type(error).__name__+': '+str(error))
        receipt['stopped_at']=time.time();atomic_json(run/'player-lifecycle.json',receipt)
        for sig,handler in old.items():signal.signal(sig,handler)
    return receipt.get('exit_code',1)


if __name__=='__main__':raise SystemExit(supervise(*sys.argv[1:]))
