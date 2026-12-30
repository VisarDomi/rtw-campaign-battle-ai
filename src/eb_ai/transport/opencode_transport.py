"""OpenCode CLI transport for game decisions (e.g. DeepSeek V4.1 Flash on the
user's OpenCode Go plan).

Same isolation as the manga search server: its own configuration, state and
cache directories, a single tool-less agent whose system prompt is this
request's instructions, every permission denied, no project/Claude Code
files. The data folder (and with it the existing OpenCode Go login) is the
user's own; no key is copied. Each request runs in an owned process group
with ``--standalone`` (a private server that ends with the process), and its
session is deleted afterwards so large game reports do not pile up in the
user's OpenCode database.

The free OpenCode Zen models (provider 'opencode') answer only requests that
carry OpenCode's own tools: with every tool denied the gateway replies "Free
usage limit reached" although the quota is fine (2026-12-16,
reports/opencode-free-deepseek.json). For them ``read`` stays offered but set
to ``ask``, which a non-interactive ``opencode run`` always rejects without
running it; everything else stays denied. A rejected attempt is tolerated,
any tool that runs still fails the decision.

OpenCode has no schema-constrained output here, so the schema travels in the
system prompt and the answer must be one JSON object. Schema conformance is
checked by the caller's pydantic model; a refused plan already returns to the
model as plan_validation_feedback.
"""
import asyncio
import hashlib
import heapq
import json
import os
from pathlib import Path
import random
import socket
import sqlite3
import ssl
import time
import weakref
from urllib.parse import urlsplit

from eb_ai.transport.codex_transport import ProviderLimitError,is_rate_limit_text,parse_reset_at,run_owned
from eb_ai.transport.claude_transport import InvalidModelAnswer
from eb_ai.transport.model_choice import active_limit,estimate_opencode_usd,failover_allowed,provider_of,record_provider_limit

from eb_ai.runtime.config import runtime_dir
ROOT=runtime_dir()/'opencode'
ATTEMPTS=2
DELETE_SECONDS=30
DEFAULT_CONCURRENCY=6  # v29 audit: turn-62 19-faction peek burst queued 5.21s med (9.71s max) behind 4 with 0 429s; 6 cuts round-start wait and leaves room for 2 battle commanders + 4 campaign calls
CONCURRENCY_ENV='EB_AI_OPENCODE_CONCURRENCY'
# A generic HTTP 429 with no reset/retryAfter is a transient concurrency throttle, not the Go usage
# allowance (2026-12-18 ds-none-long-v15: "Rate limit exceeded. Please try again later." while the usage
# API reported rolling 5%). Retry the same provider/session with bounded exponential backoff; an explicit
# retryAfterMs/Retry-After or a parsed reset remains a real limit (failover/cooldown unchanged).
TRANSIENT_429_RETRIES=4
TRANSIENT_429_BASE_DELAY=0.5
TRANSIENT_429_MAX_DELAY=8.0
# The gateway also sends Retry-After (5-15 s) on its short throttle window (2026-12-18 ds-none-long-v15f:
# header retry-after 15..5 s, usage API rolling 28% / weekly 61%, status operational; not an allowance limit).
# Respect a short Retry-After as a transient cooldown. Long headers (v15n: a burst of 429s with
# Retry-After 54..59 s while the usage API read rolling 50% / weekly 70% / monthly 62%) stalled all
# concurrent calls ~350 s, so >20 s is a real provider rate limit: fail over to Haiku for that window.
TRANSIENT_429_MAX_RETRY_AFTER=20.0
TRANSIENT_429_MAX_TOTAL_WAIT=75.0
TRANSIENT_429_JITTER=0.25
TRANSIENT_5XX_STATUSES=(502,503,504)
TRANSIENT_5XX_RETRIES=3
TRANSIENT_5XX_BASE_DELAY=1.0
_TRANSIENT_429_COOLDOWN={}
_SEMAPHORES={}
DENY_ALL={'*':'deny'}
# Free Zen models: keep one OpenCode tool in the request (see the module note); it can never run.
FREE_TIER_PERMISSION={'*':'deny','read':'ask'}
FREE_TIER_PROVIDERS=('opencode',)


def permission_for(model):
    return dict(FREE_TIER_PERMISSION if provider_of(model) in FREE_TIER_PROVIDERS else DENY_ALL)


def tool_attempts(events):
    """(rejected, other) tool attempts in the events: rejected ones never ran (permission refused)."""
    rejected,other=[],[]
    for e in events:
        part=e.get('part') or {}
        if not (e.get('type') in ('tool_use','tool') or part.get('type')=='tool'):continue
        state=part.get('state') or {}
        meta=state.get('metadata') or {}
        executed=[(meta.get(k) or {}).get('executed') for k in ('providerCall','providerResult') if isinstance(meta.get(k),dict)]
        refused=(state.get('status')=='error' and 'permission' in str(state.get('error') or '').lower()
                 and not any(x is True for x in executed))
        (rejected if refused else other).append(part.get('tool'))
    return rejected,other


class _PriorityGate:
    """Bounded concurrency gate where lower priority numbers acquire slots first.
    Foreground calls (current turn, diplomacy, battle) use priority 0; background
    plan-ahead calls use >= 10 ordered by turn distance so they never starve the live turn."""
    def __init__(self,limit:int):
        self._value=limit
        self._seq=0
        self._waiters=[]

    async def _acquire(self,priority:int=0):
        if self._value>0:
            self._value-=1
            return
        fut=asyncio.get_running_loop().create_future()
        self._seq+=1
        heapq.heappush(self._waiters,(priority,self._seq,fut))
        try:await fut
        except BaseException:
            if fut.done() and not fut.cancelled():self._release()
            raise

    def _release(self):
        while self._waiters:
            _,_,fut=heapq.heappop(self._waiters)
            if not fut.done():
                fut.set_result(None)
                return
        self._value+=1

    def acquire(self,priority:int=0):
        gate=self
        class _Ctx:
            async def __aenter__(self):
                await gate._acquire(priority)
                return gate
            async def __aexit__(self,*exc):
                gate._release()
        return _Ctx()

    async def __aenter__(self):
        await self._acquire(0)
        return self

    async def __aexit__(self,*exc):
        self._release()


def _concurrency_gate():
    """Bound concurrent OpenCode CLI requests per event loop so plan-ahead never spams OpenCode servers."""
    limit=max(1,int(os.environ.get(CONCURRENCY_ENV) or DEFAULT_CONCURRENCY))
    loop=asyncio.get_running_loop()
    gate=_SEMAPHORES.get((id(loop),limit))
    if gate is None:
        gate=_PriorityGate(limit)
        _SEMAPHORES[(id(loop),limit)]=gate
    return gate


def _error_reset_at(error,message,now=None):
    """Honor OpenCode's explicit retryAfterMs when present, else parse the message text."""
    retry_ms=error.get('retryAfterMs')
    if retry_ms is None and isinstance(error.get('data'),dict):
        retry_ms=error['data'].get('retryAfterMs')
    if isinstance(retry_ms,(int,float)) and retry_ms>0:
        return (time.time() if now is None else now)+float(retry_ms)/1000.0
    return parse_reset_at(message,now=now)


def model_ref(model,effort):
    """'opencode-go/deepseek-v4.1-flash' + 'max' -> 'opencode-go/deepseek-v4.1-flash#max'."""
    return model+('#'+effort if effort and effort!='default' else '')


def child_environment(call,config,base=None):
    env={k:v for k,v in dict(os.environ if base is None else base).items() if not k.startswith('OPENCODE_')}
    for name in ('config','state','cache'):(ROOT/name).mkdir(parents=True,exist_ok=True)
    env.update(XDG_CONFIG_HOME=str(ROOT/'config'),XDG_STATE_HOME=str(ROOT/'state'),XDG_CACHE_HOME=str(ROOT/'cache'),
               OPENCODE_CONFIG=str(config),OPENCODE_DISABLE_PROJECT_CONFIG='1',OPENCODE_DISABLE_CLAUDE_CODE='1',
               OPENCODE_DISABLE_FILEWATCHER='1',OPENCODE_DISABLE_FFF='1')
    return env


def system_text(instructions,schema):
    """The agent system prompt: instructions with the static JSON schema placed at the end of
    Part A (before per-faction Part B) so all 20 factions share the full Part A + Schema prefix."""
    text=Path(instructions).read_text()
    schema_block=('\n\nReply with exactly one compact minified JSON object and nothing else: '
                  'no prose, no markdown, no code fences, no unnecessary whitespace or newlines. Use no tools. It must be valid against this JSON Schema:\n'+schema+'\n')
    marker='\n\nFACTION REFERENCE ('
    if marker in text:
        head,tail=text.split(marker,1)
        return head+schema_block+marker+tail
    return text+schema_block


def write_config(call,instructions,schema,model='opencode-go/deepseek-v4.1-flash'):
    system=call/'system.txt'
    system.write_text(system_text(instructions,schema))
    # Only the decision's own provider: with every provider enabled, OpenCode's session-title
    # call went to another provider's small model and the decision never started (2026-12-10).
    config={'$schema':'https://opencode.ai/config.json','enabled_providers':[model.split('/',1)[0]],
            'model':model,'small_model':model,'autoupdate':False,'share':'disabled','snapshot':False,
            'plugin':[],'mcp':{},'lsp':False,'formatter':False,'instructions':[],'permission':permission_for(model),
            'agent':{'decide':{'mode':'primary','description':'One game decision as JSON; no tools.',
                               'prompt':'{file:'+str(system.absolute())+'}','permission':permission_for(model)}}}
    path=(call/'opencode.json').absolute();path.write_text(json.dumps(config,indent=1));return path


def command(owner):
    return [owner.bin,'run','--standalone','--archived','--format','json','--agent','decide','--title','eb decision',
            '-m',model_ref(owner.model,owner.effort)]


def read_events(path):
    events=[]
    for line in path.read_text(errors='replace').splitlines():
        try:events.append(json.loads(line))
        except json.JSONDecodeError:continue
    return events


def extract_object(text):
    """The JSON object in a reply, tolerating code fences or a stray sentence."""
    text=text.strip()
    if text.startswith('```'):
        text=text.split('\n',1)[1] if '\n' in text else ''
        text=text.rsplit('```',1)[0]
    try:value=json.loads(text)
    except json.JSONDecodeError:
        start,end=text.find('{'),text.rfind('}')
        if start<0 or end<=start:raise
        value=json.loads(text[start:end+1])
    if not isinstance(value,dict):raise ValueError('The reply is JSON but not one object')
    return value


def usage_of(events):
    total={'input_tokens':0,'output_tokens':0,'reasoning_tokens':0,'cache_read_input_tokens':0,'cache_creation_input_tokens':0,'cost':0.0,'steps':0}
    for e in events:
        if e.get('type')!='step_finish':continue
        part=e.get('part') or {};tokens=part.get('tokens') or {};cache=tokens.get('cache') or {}
        total['input_tokens']+=tokens.get('input') or 0;total['output_tokens']+=tokens.get('output') or 0
        total['reasoning_tokens']+=tokens.get('reasoning') or 0;total['cache_read_input_tokens']+=cache.get('read') or 0
        total['cache_creation_input_tokens']+=cache.get('write') or 0;total['cost']+=part.get('cost') or 0;total['steps']+=1
    return total


async def delete_session(owner,call,env,session):
    """Best effort: an undeleted session is only disk use, never a game effect."""
    try:
        proc=await asyncio.create_subprocess_exec(owner.bin,'session','delete',session,'--standalone',cwd=call,env=env,
            stdin=asyncio.subprocess.DEVNULL,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL,start_new_session=True)
        try:return await asyncio.wait_for(proc.wait(),timeout=DELETE_SECONDS)==0
        except asyncio.TimeoutError:
            proc.kill();await proc.wait();return False
    except OSError:return False


def static_work_dir():
    """Shared empty working directory for OpenCode calls so OpenCode's injected <env> Working directory
    and x-opencode-project stay identical across calls instead of busting prompt cache with per-call UUIDs."""
    work=ROOT/'work'
    work.mkdir(parents=True,exist_ok=True)
    return work


# ---------------------------------------------------------------------------------------------------------------
# Direct HTTP transport for OpenCode Go (opencode-go/* models).
#
# The OpenCode CLI creates a fresh session per call, deleting it afterwards. That costs ~3 s of server startup
# per decision and sends a new x-opencode-session every time, so the Go gateway cannot keep a conversation on
# one backend for prompt caching. It also rejects the "#none" effort variant for DeepSeek even though the
# gateway accepts reasoning_effort="none" (no thinking tokens). The direct client below sends the same chat
# completions request, a stable deterministic conversation session id per faction/battle, streams SSE with
# exact timing, and reads the user's OpenCode Go key from the OpenCode credential store (never copied).
GO_BASE_URL='https://opencode.ai/inference/go/openai/v1'
HTTP_ATTEMPTS=ATTEMPTS
# Reuse HTTP/1.1 keep-alive connections and one TLS context: every call previously did a fresh TCP+TLS
# handshake (headers/ttft include it) and loaded CA certs; keep idle sockets per origin and close stale ones.
HTTP_POOL_IDLE_SECONDS=60.0
HTTP_POOL_MAX_IDLE=6
_HTTP_POOLS=weakref.WeakKeyDictionary()
_SSL_CONTEXTS={}

def _ssl_context(scheme):
    context=_SSL_CONTEXTS.get(scheme)
    if context is None:
        context=ssl.create_default_context() if scheme=='https' else None
        _SSL_CONTEXTS[scheme]=context
    return context

def _http_pool(loop):
    pool=_HTTP_POOLS.get(loop)
    if pool is None:
        pool={};_HTTP_POOLS[loop]=pool
    return pool

async def _acquire_http_connection(scheme,host,port,ssl_context):
    loop=asyncio.get_running_loop();key=(scheme,host,port);pool=_http_pool(loop);now=time.monotonic()
    entries=pool.get(key)
    while entries:
        writer,reader,at=entries.pop()
        if writer.is_closing() or reader.at_eof() or now-at>HTTP_POOL_IDLE_SECONDS:
            try:writer.close()
            except Exception:pass
            continue
        return reader,writer,key,True
    reader,writer=await asyncio.open_connection(host,port,ssl=ssl_context,server_hostname=host if scheme=='https' else None,limit=1<<20)
    try:
        sock=writer.get_extra_info('socket')
        if sock is not None:sock.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
    except OSError:pass
    return reader,writer,key,False

def _release_http_connection(key,reader,writer,keep):
    if keep and not writer.is_closing() and not reader.at_eof():
        entries=_http_pool(asyncio.get_running_loop()).setdefault(key,[])
        if len(entries)<HTTP_POOL_MAX_IDLE:
            entries.append((writer,reader,time.monotonic()));return True
    try:writer.close()
    except Exception:pass
    return False

async def close_idle_http_connections():
    """Close idle pooled connections for the current event loop (tests, shutdown)."""
    try:loop=asyncio.get_running_loop()
    except RuntimeError:return
    pool=_HTTP_POOLS.pop(loop,{})
    writers=[writer for entries in pool.values() for writer,_,_ in entries]
    for writer in writers:
        try:writer.close()
        except Exception:pass
    for writer in writers:
        try:await asyncio.wait_for(writer.wait_closed(),timeout=1)
        except Exception:pass

def _opencode_db():
    root=Path(os.environ.get('XDG_DATA_HOME') or (Path.home()/'.local/share'))
    return root/'opencode/opencode.db'

def http_api_key(provider='opencode-go'):
    """OpenCode Go key from the environment or the user's OpenCode credential database (read-only)."""
    env=os.environ.get('OPENCODE_API_KEY')
    if env:return env
    path=_opencode_db()
    if not path.exists():return None
    try:
        db=sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True)
        try:
            row=db.execute("select value from credential where integration_id=? and active=1 order by time_updated desc limit 1",(provider,)).fetchone()
        finally:db.close()
        if not row:return None
        data=json.loads(row[0])
        return data.get('key') if isinstance(data,dict) else None
    except (OSError,sqlite3.Error,ValueError,TypeError):return None

def http_session_id(owner):
    """Deterministic stable session id for one model conversation (prefix cache routing on the Go gateway)."""
    key=getattr(owner,'session_key',None) or ('default:'+str(owner.model))
    return 'ses_'+hashlib.sha256((str(owner.model)+'|'+str(key)).encode()).hexdigest()

def http_base_url(owner):
    return getattr(owner,'http_base_url',None) or os.environ.get('EB_AI_OPENCODE_HTTP_URL') or GO_BASE_URL

def http_request_body(owner,system,prompt):
    body={'model':owner.model.split('/',1)[1],'messages':[{'role':'system','content':system},{'role':'user','content':prompt}],
          'stream':True,'stream_options':{'include_usage':True}}
    if getattr(owner,'effort',None) not in (None,'','default'):
        body['reasoning_effort']=owner.effort
    return body

def http_request_headers(owner,key,session_id,length):
    # Same sticky-session headers OpenCode itself sends (x-opencode-session is the stable conversation id).
    return {'Host':'', 'Connection':'keep-alive','Content-Type':'application/json','Accept':'text/event-stream',
            'User-Agent':'eb-ai/1.0','Authorization':'Bearer '+key,
            'x-opencode-session-id':session_id,'x-session-affinity':session_id,'X-Session-Id':session_id,
            'x-opencode-session':session_id,'x-opencode-project':'eb-ai','x-opencode-client':'eb-ai'}

def _retry_after_seconds(value):
    if value is None:return None
    text=str(value).strip()
    try:
        seconds=float(text)
        return seconds if seconds>0 else None
    except ValueError:pass
    try:
        from email.utils import parsedate_to_datetime
        when=parsedate_to_datetime(text)
        seconds=when.timestamp()-time.time()
        return seconds if seconds>0 else None
    except (TypeError,ValueError,OverflowError):return None


USAGE_LIMIT_WORDS=('5-hour','five-hour','weekly','monthly','usage limit','quota','allowance','subscription','insufficient_quota','free usage')


def _http_limit_error(status,error,headers,message,model):
    now=time.time()
    retry_ms=error.get('retryAfterMs') if isinstance(error,dict) else None
    if retry_ms is None and isinstance(error,dict) and isinstance(error.get('data'),dict):retry_ms=error['data'].get('retryAfterMs')
    header_seconds=_retry_after_seconds(headers.get('retry-after')) if headers else None
    etype=str((error or {}).get('type') or '') if isinstance(error,dict) else ''
    usage_limit=any(word in (str(message)+' '+etype).lower() for word in USAGE_LIMIT_WORDS)
    reset_at=None;explicit_reset=False;transient=False;transient_delay=None
    if isinstance(retry_ms,(int,float)) and retry_ms>0:
        reset_at=now+float(retry_ms)/1000.0;explicit_reset=True
    elif header_seconds is not None:
        reset_at=now+header_seconds;explicit_reset=True
        if status in (0,429) and not usage_limit and header_seconds<=TRANSIENT_429_MAX_RETRY_AFTER:
            transient=True;transient_delay=header_seconds
    if reset_at is None:
        parsed=parse_reset_at(message,now=now)
        if parsed is not None:reset_at=parsed;explicit_reset=True
    if reset_at is None and status in (0,429) and not usage_limit:
        transient=True
    limit=(status==429 or any(k in etype.lower() for k in ('rate','limit','quota','429')) or is_rate_limit_text(message))
    if not limit:return None
    error_out=ProviderLimitError('OpenCode game decision rate-limited: '+message[:500],provider=provider_of(model),model=model,reset_at=reset_at)
    error_out.status_code=status
    error_out.explicit_reset=explicit_reset
    error_out.transient=transient
    error_out.transient_delay=transient_delay
    error_out.retry_after_seconds=header_seconds
    error_out.usage_limit=usage_limit
    return error_out


def _transient_429_delay(error,retry_index):
    fixed=getattr(error,'transient_delay',None) if error is not None else None
    base=float(fixed) if fixed is not None else min(TRANSIENT_429_MAX_DELAY,TRANSIENT_429_BASE_DELAY*(2**retry_index))
    return max(0.0,base+random.uniform(0,TRANSIENT_429_JITTER))


def _transient_rate_limit(error):
    return bool(getattr(error,'transient',False))


async def _wait_transient_cooldown(model):
    provider=provider_of(model);until=_TRANSIENT_429_COOLDOWN.get(provider,0.0)
    wait=until-time.time()
    if wait<=0:return 0.0
    await asyncio.sleep(wait)
    return wait


def _record_rate_limit_retry(records,status,message,call,error=None,model=None):
    retry_index=len(records)
    delay=round(_transient_429_delay(error,retry_index),3)
    record={'attempt':retry_index+1,'status':status,'message':str(message)[:240],'delay_seconds':delay,'at':round(time.time(),3)}
    if getattr(error,'transient_delay',None) is not None:record['retry_after_seconds']=error.transient_delay
    records.append(record)
    if model:
        provider=provider_of(model);_TRANSIENT_429_COOLDOWN[provider]=max(_TRANSIENT_429_COOLDOWN.get(provider,0.0),time.time()+delay)
    return delay


def _limit_response_evidence(status,headers,error,message,limit_error):
    safe_headers={k:v for k,v in (headers or {}).items() if k in ('retry-after','retry-after-ms','server-timing','x-opencode-log-id','cf-ray','date','content-type','server')}
    err=error if isinstance(error,dict) else {}
    return {'status':status,'headers':safe_headers,'error':{k:err.get(k) for k in ('type','code','message','retryAfterMs') if err.get(k) is not None},
            'message':str(message)[:500],'explicit_reset':bool(getattr(limit_error,'explicit_reset',False)),
            'reset_at':getattr(limit_error,'reset_at',None),'at':round(time.time(),3)}


def _attach_rate_limit_evidence(error,records,call,response=None):
    error.rate_limit_retries=len(records)
    if records:error.rate_limit_retry_records=json.loads(json.dumps(records))
    if response is not None:
        error.http_response=response
        try:(call/'rate-limit-response.json').write_text(json.dumps(response,indent=1)+'\n')
        except OSError:pass
    if records:
        try:(call/'rate-limit-retries.json').write_text(json.dumps(records,indent=1)+'\n')
        except OSError:pass
    return error

async def _iter_http_body(reader,headers):
    if 'chunked' in str(headers.get('transfer-encoding','')).lower():
        while True:
            line=await reader.readline()
            if not line:return
            size_text=line.split(b';',1)[0].strip()
            try:size=int(size_text,16)
            except ValueError:raise RuntimeError('Bad chunked HTTP response')
            if size==0:
                while True:
                    trailer=await reader.readline()
                    if not trailer or trailer in (b'\r\n',b'\n'):break
                return
            remaining=size
            while remaining>0:
                data=await reader.readexactly(min(remaining,65536));remaining-=len(data);yield data
            await reader.readline() # trailing CRLF
    elif 'content-length' in headers:
        remaining=int(headers['content-length'])
        while remaining>0:
            data=await reader.read(min(remaining,65536))
            if not data:raise RuntimeError('Incomplete HTTP response body')
            remaining-=len(data);yield data
    else:
        while True:
            data=await reader.read(65536)
            if not data:return
            yield data

async def _http_exchange(owner,key,session_id,body,timeout):
    """One streaming chat-completions request. Returns (status,headers,events,timing).
    Reuses an idle keep-alive connection when available; a failed reused socket before the status
    line is replaced once by a fresh connection (the request is read-only to game state)."""
    base=http_base_url(owner).rstrip('/');parts=urlsplit(base)
    scheme=parts.scheme or 'https';host=parts.hostname
    port=parts.port or (443 if scheme=='https' else 80)
    path=parts.path.rstrip('/')+'/chat/completions'
    payload=json.dumps(body,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
    headers=http_request_headers(owner,key,session_id,len(payload))
    headers['Host']=host if port in (443,80) else host+':'+str(port)
    request=(f'POST {path} HTTP/1.1\r\n'+''.join(f'{k}: {v}\r\n' for k,v in headers.items())+
             f'Content-Length: {len(payload)}\r\n\r\n').encode()+payload
    t0=time.monotonic();timing={};events=[]
    owner.last_request_cleanup_confirmed=False
    ssl_context=_ssl_context(scheme) if scheme=='https' else None
    reader=writer=pool_key=None;persistent=False;pooled=False;reused_for_request=False
    try:
        async with asyncio.timeout(timeout):
            for connection_attempt in (0,1):
                reused=False
                try:
                    connect_t0=time.monotonic()
                    reader,writer,pool_key,reused=await _acquire_http_connection(scheme,host,port,ssl_context)
                    if not reused:timing['connect_seconds']=round(timing.get('connect_seconds',0.0)+time.monotonic()-connect_t0,3)
                    writer.write(request);await writer.drain()
                    status_line=await reader.readline()
                    if not status_line:
                        if reused and connection_attempt==0:raise ConnectionError('reused HTTP keep-alive connection closed before a status line')
                        raise RuntimeError('OpenCode HTTP request returned no status')
                    fields=status_line.decode('latin-1').split(None,2)
                    status=int(fields[1])
                    response_headers={}
                    while True:
                        line=await reader.readline()
                        if not line or line in (b'\r\n',b'\n'):break
                        k,_,v=line.decode('latin-1').partition(':');response_headers[k.strip().lower()]=v.strip()
                    reused_for_request=reused
                    break
                except (ConnectionError,asyncio.IncompleteReadError,OSError) as error:
                    if writer is not None:
                        try:writer.close()
                        except Exception:pass
                    reader=writer=pool_key=None
                    if reused and connection_attempt==0:
                        timing['connection_reuse_retries']=timing.get('connection_reuse_retries',0)+1
                        continue
                    raise
            timing['headers_seconds']=round(time.monotonic()-t0,3)
            if response_headers.get('server-timing'):timing['server_timing']=response_headers['server-timing']
            persistent=(fields[0]=='HTTP/1.1' and str(response_headers.get('connection','')).lower()!='close')
            if status!=200:
                raw=bytearray();complete=True
                async for chunk in _iter_http_body(reader,response_headers):
                    raw.extend(chunk)
                    if len(raw)>=65536:complete=False;break
                timing['request_seconds']=round(time.monotonic()-t0,3)
                timing['connection_reused']=bool(reused_for_request)
                keep=persistent and complete and status<500
                timing['connection_kept_alive']=bool(keep)
                pooled=_release_http_connection(pool_key,reader,writer,keep)
                return status,response_headers,raw.decode(errors='replace'),timing
            buffer=b'';pending=''
            async for chunk in _iter_http_body(reader,response_headers):
                buffer+=chunk
                while b'\n' in buffer:
                    raw_line,buffer=buffer.split(b'\n',1)
                    line=raw_line.decode('utf-8','replace').strip()
                    if not line.startswith('data:'):continue
                    payload_text=line[5:].strip()
                    if payload_text=='[DONE]':
                        timing['done']=True;continue
                    try:event=json.loads(payload_text)
                    except json.JSONDecodeError:
                        pending+=payload_text
                        try:event=json.loads(pending);pending=''
                        except json.JSONDecodeError:continue
                    event_time=round(time.monotonic()-t0,3)
                    events.append((event_time,event))
            if buffer.strip().startswith(b'data:'):
                payload_text=buffer.decode('utf-8','replace').strip()[5:].strip()
                if payload_text and payload_text!='[DONE]':
                    try:events.append((round(time.monotonic()-t0,3),json.loads(payload_text)))
                    except json.JSONDecodeError:pass
            pooled=_release_http_connection(pool_key,reader,writer,persistent)
    finally:
        if writer is not None and not pooled:
            try:
                writer.close();await asyncio.shield(asyncio.wait_for(writer.wait_closed(),timeout=2))
            except BaseException:pass
        owner.last_request_cleanup_confirmed=True
    timing['request_seconds']=round(time.monotonic()-t0,3)
    timing['connection_reused']=bool(reused_for_request)
    timing['connection_kept_alive']=bool(pooled)
    return 200,response_headers,events,timing

def _parse_http_events(events):
    """Accumulate SSE deltas into response text and provider usage."""
    text=[];reasoning=[];usage_raw=None;finish_reason=None;errors=[];timeline={}
    for at,event in events:
        if not isinstance(event,dict):continue
        if 'error' in event and event.get('error') is not None:
            errors.append(event);continue
        if event.get('type')=='error':errors.append(event);continue
        if isinstance(event.get('usage'),dict):usage_raw=event['usage']
        choice=(event.get('choices') or [{}])[0] if isinstance(event.get('choices'),list) else {}
        if not isinstance(choice,dict):continue
        if choice.get('finish_reason') is not None:finish_reason=choice.get('finish_reason')
        delta=choice.get('delta') or choice.get('message') or {}
        if not isinstance(delta,dict):continue
        rc=delta.get('reasoning_content') or delta.get('reasoning') or ''
        content=delta.get('content') or ''
        if (rc or content) and timeline.get('ttft_seconds') is None:timeline['ttft_seconds']=at
        if rc:
            reasoning.append(rc)
            if timeline.get('reasoning_start') is None:timeline['reasoning_start']=at
            timeline['reasoning_end']=at
        if content:
            text.append(content)
            if timeline.get('first_content_seconds') is None:timeline['first_content_seconds']=at
            timeline['last_content_seconds']=at
    return ''.join(text),''.join(reasoning),usage_raw,finish_reason,errors,timeline

def _usage_from_http(raw,model,timing,attempt,session_id):
    raw=raw if isinstance(raw,dict) else {}
    prompt=int(raw.get('prompt_tokens') or 0)
    completion=int(raw.get('completion_tokens') or 0)
    details=raw.get('completion_tokens_details') or {}
    prompt_details=raw.get('prompt_tokens_details') or {}
    reasoning=int(details.get('reasoning_tokens') or 0)
    cached=int(prompt_details.get('cached_tokens') or 0)
    usage={'input_tokens':max(0,prompt-cached),'output_tokens':max(0,completion-reasoning),'reasoning_tokens':reasoning,
           'cache_read_input_tokens':cached,'cache_creation_input_tokens':0,'cost':0.0,'steps':1,
           'attempts':attempt,'session_deleted':None,'http':True,
           'request_seconds':timing.get('request_seconds'),'headers_seconds':timing.get('headers_seconds'),
           'ttft_seconds':timing.get('ttft_seconds'),'connect_seconds':timing.get('connect_seconds',0.0),
           'session_key_id':session_id,
           'connection_reused':bool(timing.get('connection_reused')),
           'connection_kept_alive':bool(timing.get('connection_kept_alive'))}
    if timing.get('server_timing'):usage['server_timing']=timing['server_timing']
    if timing.get('connection_reuse_retries'):usage['connection_reuse_retries']=timing['connection_reuse_retries']
    if timing.get('ttft_seconds') is not None and timing.get('request_seconds') is not None:
        span=float(timing['request_seconds'])-float(timing['ttft_seconds'])
        if span>0 and (completion+reasoning)>0:usage['decode_tps']=round((completion+reasoning)/span,1)
    if timing.get('finish_reason'):usage['finish_reason']=timing['finish_reason']
    est_usd,basis=estimate_opencode_usd(model,usage);usage['api_equivalent_usd']=est_usd
    if basis:usage['api_equivalent_basis']=basis
    return usage

async def http_request_json(owner,call,instructions,prompt,key=None):
    prompt_schema=getattr(owner,'prompt_schema',None)
    schema_value=prompt_schema if prompt_schema is not None else json.loads(owner.schema.read_text())
    schema=json.dumps(schema_value,separators=(',',':')) if not isinstance(schema_value,str) else schema_value
    system=system_text(instructions,schema);(call/'system.txt').write_text(system)
    key=key or http_api_key(provider_of(owner.model))
    if not key:raise RuntimeError('OpenCode Go API key is unavailable')
    session_id=http_session_id(owner)
    feedback='';rate_limit_retries=[];gateway_retries=[];retry_wait=0.0
    priority=int(getattr(owner,'request_priority',0) or 0)
    allow_failover=failover_allowed(getattr(owner,'allow_failover',False))
    for attempt in range(1,HTTP_ATTEMPTS+1):
        suffix='' if attempt==1 else '-'+str(attempt)
        body=http_request_body(owner,system,prompt+feedback)
        while True:
            retry_wait+=await _wait_transient_cooldown(owner.model)
            async with _concurrency_gate().acquire(priority):
                if allow_failover:
                    lim=active_limit(owner.model)
                    if lim is not None:
                        err=ProviderLimitError(lim['reason'],provider=lim['provider'],model=owner.model,reset_at=lim['reset_at'])
                        err.skipped_via_cache=True
                        raise err
                try:
                    status,response_headers,payload,timing=await _http_exchange(owner,key,session_id,body,owner.timeout)
                except ProviderLimitError:
                    raise
            retry_delay=None
            if status!=200:
                raw=payload if isinstance(payload,str) else ''
                try:data=json.loads(raw) if raw else {}
                except json.JSONDecodeError:data={}
                error=data.get('error') if isinstance(data,dict) and isinstance(data.get('error'),dict) else (data if isinstance(data,dict) else {})
                message=str((error or {}).get('message') or data.get('message') if isinstance(data,dict) else raw[:500])[:500]
                limit_error=_http_limit_error(status,error,response_headers,message or raw[:500],owner.model)
                if limit_error is not None:
                    evidence=_limit_response_evidence(status,response_headers,error,message or raw[:500],limit_error)
                    transient=_transient_rate_limit(limit_error)
                    if transient and len(rate_limit_retries)<TRANSIENT_429_RETRIES and retry_wait+_transient_429_delay(limit_error,len(rate_limit_retries))<=TRANSIENT_429_MAX_TOTAL_WAIT:
                        retry_delay=_record_rate_limit_retry(rate_limit_retries,status,message or raw[:500],call,error=limit_error,model=owner.model)
                    else:
                        if transient and limit_error.reset_at is None:limit_error.reset_at=time.time()+max(15.0,float(getattr(limit_error,'transient_delay',None) or 15.0))
                        if allow_failover:record_provider_limit(owner.model,limit_error.reason,reset_at=limit_error.reset_at)
                        raise _attach_rate_limit_evidence(limit_error,rate_limit_retries,call,evidence)
                elif status in TRANSIENT_5XX_STATUSES and len(gateway_retries)<TRANSIENT_5XX_RETRIES:
                    delay=round(TRANSIENT_5XX_BASE_DELAY*(2**len(gateway_retries))+random.uniform(0,0.25),3)
                    gateway_retries.append({'attempt':len(gateway_retries)+1,'status':status,'message':message[:240],'delay_seconds':delay,'at':round(time.time(),3)})
                    retry_delay=delay
                else:
                    raise RuntimeError('OpenCode HTTP game decision failed (HTTP '+str(status)+'): '+message[:500])
            else:
                events=payload if isinstance(payload,list) else []
                text,reasoning,usage_raw,finish_reason,errors,timeline=_parse_http_events(events)
                if errors:
                    last=errors[-1];error=last.get('error') if isinstance(last.get('error'),dict) else last
                    message=str(error.get('message') or error.get('type') or 'OpenCode stream error')[:500]
                    limit_error=_http_limit_error(int(error.get('status') or 0),error,response_headers,message,owner.model)
                    if limit_error is not None:
                        evidence=_limit_response_evidence(int(error.get('status') or 0),response_headers,error,message,limit_error)
                        transient=_transient_rate_limit(limit_error)
                        if transient and len(rate_limit_retries)<TRANSIENT_429_RETRIES and retry_wait+_transient_429_delay(limit_error,len(rate_limit_retries))<=TRANSIENT_429_MAX_TOTAL_WAIT:
                            retry_delay=_record_rate_limit_retry(rate_limit_retries,int(error.get('status') or 0),message,call,error=limit_error,model=owner.model)
                        else:
                            if transient and limit_error.reset_at is None:limit_error.reset_at=time.time()+max(15.0,float(getattr(limit_error,'transient_delay',None) or 15.0))
                            if allow_failover:record_provider_limit(owner.model,limit_error.reason,reset_at=limit_error.reset_at)
                            raise _attach_rate_limit_evidence(limit_error,rate_limit_retries,call,evidence)
                    else:
                        raise RuntimeError('OpenCode HTTP game decision failed: '+message)
                else:
                    break
            if retry_delay is not None:
                retry_wait+=retry_delay;await asyncio.sleep(retry_delay)
        timing.update(timeline);timing['finish_reason']=finish_reason
        events_log=[{'type':'step_start','timestamp':int(time.time()*1000),'sessionID':session_id},
                    {'type':'text','sessionID':session_id,'part':{'type':'text','text':text}},
                    {'type':'step_finish','sessionID':session_id,'part':{'type':'step-finish','tokens':usage_raw,'finish_reason':finish_reason}}]
        (call/('opencode-events'+suffix+'.jsonl')).write_text('\n'.join(json.dumps(e,separators=(',',':')) for e in events_log)+'\n')
        usage=_usage_from_http(usage_raw,owner.model,timing,attempt,session_id)
        usage['rate_limit_retries']=len(rate_limit_retries)
        if retry_wait:usage['rate_limit_wait_seconds']=round(retry_wait,3)
        if rate_limit_retries:
            usage['rate_limit_retry_statuses']=[r['status'] for r in rate_limit_retries]
            usage['rate_limit_retry_records']=list(rate_limit_retries)
        if gateway_retries:
            usage['gateway_retries']=len(gateway_retries)
            usage['gateway_retry_records']=list(gateway_retries)
        try:data=extract_object(text)
        except ValueError as error:
            if attempt<HTTP_ATTEMPTS:
                feedback=('\n\nYour previous reply was not one valid JSON object ('+str(error)[:200]+'). '
                          'Reply again with exactly one JSON object matching the schema.')
                continue
            raise InvalidModelAnswer('The previous answer was not one JSON object after repeated attempts. '
                'Return one valid plan with exact offered IDs and catalog targets.') from error
        text=json.dumps(data,separators=(',',':'),allow_nan=False)
        with (call/'plan.json').open('x') as answer:answer.write(text)
        return text,usage


async def request_json(owner,call,instructions,prompt):
    if (getattr(owner,'opencode_http',False) and provider_of(owner.model)=='opencode-go'
            and os.environ.get('EB_AI_OPENCODE_HTTP')!='0'):
        key=http_api_key(provider_of(owner.model))
        if key:return await http_request_json(owner,call,instructions,prompt,key)
    schema=json.dumps(json.loads(owner.schema.read_text()),separators=(',',':'))
    config=write_config(call,instructions,schema,owner.model);env=child_environment(call,config)
    work=static_work_dir()
    feedback=''
    priority=int(getattr(owner,'request_priority',0) or 0)
    allow_failover=failover_allowed(getattr(owner,'allow_failover',False))
    for attempt in range(1,ATTEMPTS+1):
        suffix='' if attempt==1 else '-'+str(attempt)
        output='opencode-events'+suffix+'.jsonl'
        async with _concurrency_gate().acquire(priority):
            if allow_failover:
                lim=active_limit(owner.model)
                if lim is not None:
                    err=ProviderLimitError(lim['reason'],provider=lim['provider'],model=owner.model,reset_at=lim['reset_at'])
                    err.skipped_via_cache=True
                    raise err
            code=await run_owned(owner,command(owner),call,prompt+feedback,output=output,errors='stderr'+suffix+'.txt',env=env,cwd=work)
            events=read_events(call/output)
            errors=[e.get('error') or {} for e in events if e.get('type')=='error']
            limit_error=None
            if errors:
                last=errors[-1]
                etype=str(last.get('type') or '')
                emsg=str(last.get('message') or etype)[:500]
                status=last.get('status') or last.get('statusCode') or (last.get('data') or {}).get('statusCode')
                if status==429 or any(k in etype.lower() for k in ('rate','limit','quota','429')) or is_rate_limit_text(emsg):
                    limit_error=ProviderLimitError('OpenCode game decision rate-limited: '+emsg,
                                                   provider=provider_of(owner.model),model=owner.model,reset_at=_error_reset_at(last,emsg))
            elif code:
                stderr_path=call/('stderr'+suffix+'.txt')
                stderr=stderr_path.read_text(errors='replace')[:500] if stderr_path.exists() else ''
                if is_rate_limit_text(stderr):
                    limit_error=ProviderLimitError('OpenCode game decision rate-limited (exit '+str(code)+'): '+stderr,
                                                   provider=provider_of(owner.model),model=owner.model,reset_at=parse_reset_at(stderr))
            if limit_error is not None and allow_failover:
                record_provider_limit(owner.model,limit_error.reason,reset_at=limit_error.reset_at)
        sessions={e.get('sessionID') for e in events if e.get('sessionID')}
        deleted=all([await delete_session(owner,call,env,s) for s in sessions]) if sessions else None
        rejected_tools,tools=tool_attempts(events)
        if tools:raise RuntimeError('A game decision attempted a tool: '+', '.join(map(str,tools)))
        if limit_error is not None:raise limit_error
        if errors:
            last=errors[-1]
            emsg=str(last.get('message') or last.get('type') or '')[:500]
            raise RuntimeError('OpenCode game decision failed: '+emsg)
        if code:
            stderr_path=call/('stderr'+suffix+'.txt')
            raise RuntimeError('OpenCode game decision failed (exit '+str(code)+'); see '+str(stderr_path))
        text=''.join((e.get('part') or {}).get('text') or '' for e in events if e.get('type')=='text')
        try:data=extract_object(text)
        except ValueError as error:
            if attempt<ATTEMPTS:
                feedback=('\n\nYour previous reply was not one valid JSON object ('+str(error)[:200]+'). '
                          'Reply again with exactly one JSON object matching the schema.')
                continue
            raise InvalidModelAnswer('The previous answer was not one JSON object after repeated attempts. '
                'Return one valid plan with exact offered IDs and catalog targets.') from error
        text=json.dumps(data,separators=(',',':'),allow_nan=False)
        with (call/'plan.json').open('x') as answer:answer.write(text)
        usage=usage_of(events);usage.update(attempts=attempt,session_deleted=deleted)
        if rejected_tools:usage['rejected_tool_attempts']=rejected_tools
        est_usd,basis=estimate_opencode_usd(owner.model,usage)
        usage['api_equivalent_usd']=est_usd
        if basis:usage['api_equivalent_basis']=basis
        return text,usage
