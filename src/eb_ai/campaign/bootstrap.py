"""Owned native save bootstrap after the frontend is ready, with no menu targeting."""
import asyncio
import hashlib
from pathlib import Path

CONNECT_SECONDS=180


async def load_campaign(client,session_path,save_name,helper):
    readiness=getattr(client,'autoresolve_ready',None)
    if readiness is not None:readiness.clear()
    # A cold Steam runtime start (pressure-vessel copying its runtime on first use) delayed the
    # bridge past 60 s on 2026-12-14; the game's own start has CONNECT_SECONDS.
    await asyncio.wait_for(client.connected.wait(),CONNECT_SECONDS)
    native=client.private_bootstrap_supported
    command=['/usr/bin/python3',str(helper),'--session',str(session_path),'--save',save_name,'--seconds','240']
    if native:command.append('--native-bootstrap')
    process=await asyncio.create_subprocess_exec(*command,stdout=asyncio.subprocess.PIPE)
    try:
        while line:=await process.stdout.readline():
            text=line.decode(errors='replace').rstrip();print(text,flush=True)
            if native and text=='Campaign frontend ready':
                path=Path(client.record['run'])/'mutable/EB/saves'/save_name
                await client.request({'faction':-1,'turn':-1,'serial':-1},'bootstrap_load',
                    save_name=save_name,sha256=hashlib.sha256(path.read_bytes()).hexdigest(),timeout=180)
                native=False # One request only; no replay after an uncertain effect.
        if await process.wait()!=0:raise RuntimeError('Private campaign loading failed')
        if readiness is not None:readiness.set()
    except BaseException:
        if process.returncode is None:
            process.terminate()
            try:await asyncio.wait_for(process.wait(),5)
            except TimeoutError:process.kill();await process.wait()
        raise
