"""Shared subscription process ownership for battle and campaign decisions."""
import asyncio
import json
import logging
import os
import re
import signal
import time

log=logging.getLogger(__name__)


class ProviderLimitError(RuntimeError):
    """A provider rejected a request due to a rate, usage, or quota limit."""
    def __init__(self,message,*,provider=None,model=None,reset_at=None):
        super().__init__(message)
        self.reason=str(message)
        self.provider=provider
        self.model=model
        self.reset_at=reset_at


_LIMIT_PATTERNS=(
    re.compile(r'\b429\b'),
    re.compile(r'\brate[\s_-]?limit',re.I),
    re.compile(r'\btoo\s+many\s+requests\b',re.I),
    re.compile(r'\busage\s+limit\b',re.I),
    re.compile(r'\bhit\s+your\s+limit\b',re.I),
    re.compile(r'\blimit\s+(reached|exceeded)\b',re.I),
    re.compile(r'\b(5[\s-]?hour|five[\s_-]?hour|weekly)\s+(usage\s+)?limit\b',re.I),
    re.compile(r'\bquota\s+(exceeded|exhausted|reached)\b',re.I),
    re.compile(r'\binsufficient_quota\b',re.I),
    re.compile(r'\boverloaded_error\b',re.I),
    re.compile(r'\bservice\s+overloaded\b',re.I),
    re.compile(r'\btry\s+again\s+in\s+\d',re.I),
)


def is_rate_limit_text(text):
    if not text:return False
    s=str(text)
    return any(p.search(s) for p in _LIMIT_PATTERNS)


def parse_reset_at(text,now=None):
    """Parse a relative retry/reset duration from a provider error message, or None."""
    if not text:return None
    now=time.time() if now is None else now
    s=str(text)
    m=re.search(r'(?:try\s+again|retry|resets?)\s+in\s+(?:(\d+)\s*h(?:ours?)?)?\s*(?:(\d+)\s*m(?:in(?:utes?)?)?)?\s*(?:(\d+)\s*s(?:ec(?:onds?)?)?)?',s,re.I)
    if m and any(m.groups()):
        seconds=int(m.group(1) or 0)*3600+int(m.group(2) or 0)*60+int(m.group(3) or 0)
        if seconds>0:return now+seconds
    m=re.search(r'retry[_-]?after["\':=\s]+(\d+)',s,re.I)
    if m:
        seconds=int(m.group(1))
        if seconds>0:return now+seconds
    return None


async def close_process(owner):
    proc,owner.proc=owner.proc,None
    if proc is not None and proc.returncode is None:
        try:os.killpg(proc.pid,signal.SIGTERM)
        except ProcessLookupError:pass
        try:await asyncio.wait_for(proc.wait(),timeout=5)
        except asyncio.TimeoutError:
            try:os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            await asyncio.wait_for(proc.wait(),timeout=5)


async def run_owned(owner,command,call,prompt,*,output,errors='stderr.txt',env=None,cwd=None):
    """Run one provider CLI as an owned process group; return its exit code.

    Provider output streams directly to owned files so a timeout retains its
    partial evidence. Any failure, timeout or cancellation reaps the group
    before propagating; no request is retried here."""
    owner.last_request_cleanup_confirmed=False
    with (call/output).open('xb') as events,(call/errors).open('xb') as diagnostics:
        spawning=asyncio.create_task(asyncio.create_subprocess_exec(*command,cwd=call if cwd is None else cwd,stdin=asyncio.subprocess.PIPE,
            stdout=events,stderr=diagnostics,start_new_session=True,**({'env':env} if env is not None else {})))
        try:
            try:owner.proc=await asyncio.shield(spawning)
            except asyncio.CancelledError:
                owner.proc=await spawning
                raise
            await asyncio.wait_for(owner.proc.communicate(prompt.encode()),timeout=owner.timeout)
            owner.last_request_cleanup_confirmed=True
            return owner.proc.returncode
        except BaseException:
            try:
                await close_process(owner)
                owner.last_request_cleanup_confirmed=True
            except BaseException as cleanup_error:
                raise RuntimeError('Provider process cleanup is unknown; no request retry') from cleanup_error
            raise
        finally:
            events.flush();diagnostics.flush();os.fsync(events.fileno());os.fsync(diagnostics.fileno())


async def request_json(owner,call,instructions,prompt):
    try:return await _request_json(owner,call,instructions,prompt)
    finally:
        # Within a private run the call's working files become one record in the run's store (session_store).
        # Offload file packing + rmtree to a worker thread so background plan completions never stall the event loop.
        from eb_ai.storage.session_store import archive_call
        await asyncio.to_thread(archive_call,call)


async def _dispatch_json(owner,call,instructions,prompt):
    if getattr(owner,'backend','codex')=='claude-code':
        from eb_ai.transport.claude_transport import request_json as claude_request
        return await claude_request(owner,call,instructions,prompt)
    if getattr(owner,'backend','codex')=='opencode':
        from eb_ai.transport.opencode_transport import request_json as opencode_request
        return await opencode_request(owner,call,instructions,prompt)
    answer=call/'plan.json'
    command=[owner.bin,'exec','--ignore-user-config','--ignore-rules','--skip-git-repo-check','--ephemeral',
             '--sandbox','read-only','--model',owner.model,'--json','--color','never',
             '--output-schema',str(owner.schema),'--output-last-message',str(answer),
             '-c','model_reasoning_effort='+json.dumps(owner.effort),
             '-c','model_instructions_file='+json.dumps(str(instructions)),
             '-c','project_doc_max_bytes=0','-c','web_search="disabled"']
    for feature in ('shell_tool','shell_snapshot','apps','plugins','memories','multi_agent','view_image','skill_mcp_dependency_install'):
        command+=['-c','features.'+feature+'=false']
    command+=['-']
    # No computer tool or native game order is enabled here.
    if await run_owned(owner,command,call,prompt,output='events.jsonl'):
        stderr=(call/'stderr.txt').read_text(errors='replace')[:500] if (call/'stderr.txt').exists() else ''
        if is_rate_limit_text(stderr):
            raise ProviderLimitError('Codex game decision rate-limited: '+stderr,provider='codex',model=owner.model,reset_at=parse_reset_at(stderr))
        raise RuntimeError('Codex game decision failed; see '+str(call/'stderr.txt'))
    stdout=(call/'events.jsonl').read_bytes()
    usage=None
    for line in stdout.splitlines():
        event=json.loads(line)
        if event.get('type')=='turn.completed':usage=event.get('usage')
        if event.get('item',{}).get('type') in ('command_execution','tool_call','mcp_tool_call'):
            raise RuntimeError('A game decision attempted a computer tool')
    return answer.read_text(),usage


async def _request_json(owner,call,instructions,prompt):
    from eb_ai.transport.model_choice import (active_limit,backend,binary,clear_provider_limit,failover_allowed,
                               provider_candidates,provider_of,record_provider_limit,request_timeout)
    allow=failover_allowed(getattr(owner,'allow_failover',False))
    if not allow:
        owner.last_model=owner.model;owner.last_effort=owner.effort;owner.last_failover=[]
        return await _dispatch_json(owner,call,instructions,prompt)
    available,limited=provider_candidates(owner.model,owner.effort,allow_failover=True)
    failover_log=[{'skipped_model':m,'skipped_effort':e,'provider':lim['provider'],'reason':lim['reason'],'reset_at':lim['reset_at']}
                  for m,e,lim in limited]
    if not available:
        summary='; '.join(f"{x['provider']} until {int(x['reset_at'])} ({x['reason'][:80]})" for x in failover_log)
        earliest=min(x['reset_at'] for x in failover_log) if failover_log else None
        raise ProviderLimitError('All priority providers are currently rate-limited: '+summary,
                                 provider=provider_of(owner.model),model=owner.model,reset_at=earliest)
    saved=(owner.model,owner.effort,owner.backend,owner.bin,owner.timeout)
    try:
        for index,(cand_model,cand_effort) in enumerate(available):
            existing_limit=active_limit(cand_model)
            if existing_limit is not None:
                failover_log.append({'skipped_model':cand_model,'skipped_effort':cand_effort,'provider':existing_limit['provider'],
                                     'reason':existing_limit['reason'],'reset_at':existing_limit['reset_at']})
                if index+1<len(available):continue
                summary='; '.join(f"{x['provider']}: {x['reason'][:80]}" for x in failover_log)
                earliest=min(x['reset_at'] for x in failover_log)
                raise ProviderLimitError('All priority providers hit limits: '+summary,
                                         provider=existing_limit['provider'],model=cand_model,reset_at=earliest)
            same_model=(cand_model==saved[0] and cand_effort==saved[1])
            owner.model=cand_model
            owner.effort=cand_effort
            owner.backend=saved[2] if same_model else backend(cand_model)
            owner.bin=saved[3] if same_model else binary(cand_model)
            owner.timeout=saved[4] if same_model else request_timeout(cand_model,cand_effort)
            if not owner.bin:
                raise RuntimeError('Provider CLI is not installed for '+cand_model)
            attempt_dir=call if (index==0 and not failover_log) else call/('failover-'+str(index))
            attempt_dir.mkdir(parents=True,exist_ok=True)
            try:
                text,usage=await _dispatch_json(owner,attempt_dir,instructions,prompt)
            except ProviderLimitError as error:
                prior=active_limit(cand_model)
                already_limited=prior is not None and (error.reset_at is None or float(prior['reset_at'])>=float(error.reset_at))
                entry=prior if already_limited else record_provider_limit(cand_model,error.reason,reset_at=error.reset_at)
                failover_log.append({'failed_model':cand_model,'failed_effort':cand_effort,'provider':entry['provider'],
                                     'reason':entry['reason'],'reset_at':entry['reset_at']})
                if index+1<len(available):
                    next_model,next_effort=available[index+1]
                    if not getattr(error,'skipped_via_cache',False):
                        log.warning('Provider limit on %s/%s (%s); failing over to %s/%s (reset_at=%d)',
                                    cand_model,cand_effort,entry['reason'][:120],next_model,next_effort,int(entry['reset_at']))
                    continue
                summary='; '.join(f"{x['provider']}: {x['reason'][:80]}" for x in failover_log)
                earliest=min(x['reset_at'] for x in failover_log)
                raise ProviderLimitError('All priority providers hit limits: '+summary,
                                         provider=entry['provider'],model=cand_model,reset_at=earliest) from error
            if attempt_dir!=call and not (call/'plan.json').exists() and (attempt_dir/'plan.json').exists():
                (call/'plan.json').write_text((attempt_dir/'plan.json').read_text())
            clear_provider_limit(cand_model)
            owner.last_model=cand_model;owner.last_effort=cand_effort;owner.last_failover=failover_log
            if failover_log and isinstance(usage,dict):
                usage=dict(usage,failover=failover_log,model=cand_model,effort=cand_effort)
            return text,usage
    finally:
        owner.model,owner.effort,owner.backend,owner.bin,owner.timeout=saved
