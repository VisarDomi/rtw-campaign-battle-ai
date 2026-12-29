"""Use the upstream handler, explicitly closing live clients on shutdown.

Python's asyncio server waits for connected clients when leaving its context;
the reference's listener-only shutdown could therefore leave EB connected after
Ctrl+C. No tactical or protocol behaviour is changed here.
"""
import asyncio
import json
import logging
import os
import subprocess
import time
from rome_ai import server as upstream
from eb_ai.runtime.config import docs_dir

upstream.RULES_FILE = docs_dir() / "rules.md"
upstream.STRATEGY_FILE = docs_dir() / "strategy.md"


class AlexanderWriter:
    """Translate the reference's position convention at the native boundary."""
    def __init__(self,writer,wire_log,owner_side=None,fault=None):
        self.writer=writer;self.wire_log=wire_log;self.owner_side=owner_side;self.fault=fault
    def __getattr__(self,name):return getattr(self.writer,name)
    def write(self,data):
        message=json.loads(data)
        if message.get('type')=='orders':
            for order in message.get('orders',[]):
                if order.get('cmd')=='move':order['coordinate_mode']=3
                if self.owner_side is not None:order['owner_side']=self.owner_side
        if message.get('type')=='control' and self.owner_side is not None:
            message['owner_side']=self.owner_side
            if not message.get('take') and self.fault:
                self.fault('commander fallback on side '+str(self.owner_side))
        self.wire_log.write(json.dumps({'sent_at':time.time(),'message':message})+'\n');self.wire_log.flush()
        self.writer.write((json.dumps(message,separators=(',',':'))+'\n').encode())


async def serve(host,port,general,interval,game_unit=None,game_invocation=None,spectator=False,*,ready_file=None,custom_battle=None):
    writers=set();handlers=set()
    from eb_ai.battle.arena import Arena
    generals=list(general) if spectator else [general]
    if spectator and (len(generals)!=2 or generals[0] is generals[1]):
        raise ValueError('Spectator mode requires two independent commanders')
    stopped=asyncio.get_running_loop().create_future()
    def stop_listener():
        if not stopped.done():stopped.set_result(None)
    async def handle(reader,writer):
        if writers:
            writer.close();await writer.wait_closed();return
        task=asyncio.current_task();writers.add(writer);handlers.add(task)
        upstream.LOG_DIR.mkdir(parents=True,exist_ok=True)
        wire=(upstream.LOG_DIR/('wire-'+str(time.time_ns())+'.jsonl')).open('a')
        try:
            arena=Arena(generals,interval,writer,wire,upstream.LOG_DIR,game_unit,game_invocation,
                        spectator=spectator,on_fault=stop_listener,custom_battle=custom_battle)
            await arena.run(reader)
        finally:
            writer.close();wire.close();writers.discard(writer);handlers.discard(task)
    server=await asyncio.start_server(handle,host,port,limit=upstream.MAX_LINE)
    logging.getLogger(__name__).info('listening on %s:%d',host,port)
    # Server.serve_forever() itself waits for live clients when cancelled in
    # Python 3.12, before our finally could close them. start_server is already
    # accepting; wait on our own cancellable future instead.
    pidfd=None
    try:
        if game_unit:
            def binding():
                result=subprocess.run(['systemctl','--user','show',game_unit,'--property=MainPID,InvocationID,ActiveState'],capture_output=True,text=True,check=True,timeout=5)
                return dict(line.split('=',1) for line in result.stdout.splitlines() if '=' in line)
            first=binding()
            if first.get('InvocationID')!=game_invocation or first.get('ActiveState')!='active' or not int(first.get('MainPID','0')):
                raise RuntimeError('The exact bound AI game is not running')
            pidfd=os.pidfd_open(int(first['MainPID']))
            if binding()!=first:raise RuntimeError('AI game binding changed during commander startup')
            def game_exited():
                if not stopped.done():stopped.set_result(None)
            asyncio.get_running_loop().add_reader(pidfd,game_exited)
        if ready_file is not None:
            from eb_ai.storage.receipt import atomic_json
            atomic_json(ready_file,{'phase':'listening','pid':os.getpid(),'port':port,
                'game_unit':game_unit,'game_invocation':game_invocation,'ready_at':time.time()})
        await stopped
    finally:
        if pidfd is not None:
            asyncio.get_running_loop().remove_reader(pidfd);os.close(pidfd)
        for writer in list(writers):writer.close()
        for task in list(handlers):task.cancel()
        if handlers:await asyncio.wait_for(asyncio.gather(*list(handlers),return_exceptions=True),timeout=10)
        for commander in generals:
            close=getattr(commander,'close',None)
            if close is not None:await asyncio.wait_for(close(),timeout=10)
        server.close()
        await asyncio.wait_for(server.wait_closed(),timeout=5)
