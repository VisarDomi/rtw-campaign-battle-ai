#!/usr/bin/env python3
"""Run the Win32 CPU fixture and close its exact dedicated Wine prefix.

Intended inside the recorded no-network/no-GPU namespace. Never borrows the
game's development or production prefix. A timeout remains a failed execution.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def main():
    root=Path(__file__).resolve().parents[2]
    prefix=root/'runtime/battle-ai/abi-prefix'
    if Path(os.environ.get('WINEPREFIX','')).resolve()!=prefix or not (prefix/'AI-ABI-PREFIX.json').is_file():
        raise RuntimeError('Exact dedicated ABI prefix is required')
    exe=Path(sys.argv[1]).resolve();pin=sys.argv[2]
    if not exe.is_relative_to(root/'runtime/battle-ai/build') or hashlib.sha256(exe.read_bytes()).hexdigest()!=pin:
        raise RuntimeError('Exact captured ABI executable is required')
    binaries=root/'tools/UMU-Proton-10.0-4/files/bin'
    child=None
    try:
        child=subprocess.Popen([str(binaries/'wine'),str(exe)])
        return child.wait(timeout=45)
    finally:
        # Wine services can outlive a console program and hold bwrap's owned
        # process family open. Terminate only this marked, dedicated prefix.
        result=subprocess.run([str(binaries/'wineserver'),'-k'],timeout=8)
        if result.returncode not in (0,1):raise RuntimeError('ABI wineserver cleanup failed')
        subprocess.run([str(binaries/'wineserver'),'-w'],timeout=8,check=True)
        if child is not None and child.poll() is None:
            child.wait(timeout=3)


if __name__=='__main__':raise SystemExit(main())
