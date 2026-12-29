"""Claude Code CLI transport for schema-constrained game decisions.

The CLI runs headless on the user's Claude subscription with no tools, MCP
servers, slash commands, settings sources or session persistence. It receives
text game state only and returns JSON constrained by the exact request
schema; it cannot issue game orders itself.
"""
import json
import os
from pathlib import Path

from eb_ai.transport.codex_transport import ProviderLimitError,is_rate_limit_text,parse_reset_at,run_owned

# Linux limits one argv string to 128KiB (MAX_ARG_STRLEN); the schema is an
# argument, the much larger game report travels on stdin.
MAX_SCHEMA_ARGUMENT=100_000
# Session-binding variables of a parent Claude Code process. Inheriting them
# would attach the decision to that session (and CLAUDE_EFFORT would override
# the requested effort). Credentials/provider selection are kept.
KEEP={'CLAUDE_CONFIG_DIR','CLAUDE_CODE_OAUTH_TOKEN','CLAUDE_CODE_USE_BEDROCK','CLAUDE_CODE_USE_VERTEX','CLAUDE_CODE_USE_FOUNDRY'}
DROP={'MAX_THINKING_TOKENS','ANTHROPIC_MODEL'}


def child_environment(base=None,prompt_cache=True):
    env=dict(os.environ if base is None else base)
    for key in list(env):
        if key in DROP or (key.startswith('CLAUDE') and key not in KEEP):del env[key]
    # Campaign, diplomacy and battle prompts all use a static schema and
    # static-first prefix so every call hits the provider prompt cache.
    if prompt_cache:env.pop('DISABLE_PROMPT_CACHING',None)
    else:env['DISABLE_PROMPT_CACHING']='1'
    return env


def command(owner,instructions,schema):
    return [owner.bin,'-p','--model',owner.model,'--effort',owner.effort,'--output-format','stream-json','--verbose',
            '--json-schema',schema,'--system-prompt-file',str(Path(instructions).absolute()),'--tools','',
            '--strict-mcp-config','--setting-sources','','--no-session-persistence','--disable-slash-commands']


def usage_of(result):
    u=result.get('usage') or {}
    return {'input_tokens':u.get('input_tokens',0),'cache_read_input_tokens':u.get('cache_read_input_tokens',0),
            'cache_creation_input_tokens':u.get('cache_creation_input_tokens',0),'output_tokens':u.get('output_tokens',0),
            'thinking_tokens':(u.get('output_tokens_details') or {}).get('thinking_tokens'),
            'api_equivalent_usd':result.get('total_cost_usd'),'duration_ms':result.get('duration_ms'),
            'duration_api_ms':result.get('duration_api_ms'),'turns':result.get('num_turns')}


class InvalidModelAnswer(ValueError):
    """The provider finished without a schema-valid answer: no plan exists and
    nothing was sent to the game, so callers may treat it like a refused plan."""


# A completed request that only failed schema validation has no game effect;
# one fresh process is tried before reporting an invalid answer.
ATTEMPTS=2


def read_events(path):
    events=[]
    for line in path.read_text().splitlines():
        try:events.append(json.loads(line))
        except json.JSONDecodeError:continue
    return events


def content(event):
    value=(event.get('message') or {}).get('content')
    return value if isinstance(value,list) else []


def schema_notes(events):
    notes=[str(c.get('content'))[:240] for e in events if e.get('type')=='user' for c in content(e)
           if isinstance(c,dict) and c.get('type')=='tool_result' and c.get('is_error')]
    return notes[-3:]


def _limit_reset_at(limits,message):
    for info in reversed(limits or []):
        if info.get('resetsAt'):
            try:return float(info['resetsAt'])
            except (TypeError,ValueError):pass
        windows=info.get('unifiedWindows') or {}
        resets=[float(w['resetsAt']) for w in windows.values()
                if isinstance(w,dict) and w.get('resetsAt') and float(w.get('utilization') or 0)>=0.99]
        if resets:return max(resets)
    return parse_reset_at(message)


async def request_json(owner,call,instructions,prompt):
    schema=owner.schema.read_text();json.loads(schema)
    if len(schema.encode())>MAX_SCHEMA_ARGUMENT:raise RuntimeError('Decision schema exceeds one safe command argument')
    for attempt in range(1,ATTEMPTS+1):
        suffix='' if attempt==1 else '-'+str(attempt)
        output='claude-events'+suffix+'.jsonl'
        code=await run_owned(owner,command(owner,instructions,schema),call,prompt,output=output,errors='stderr'+suffix+'.txt',env=child_environment(prompt_cache=getattr(owner,'prompt_cache',True)))
        events=read_events(call/output)
        tools={c.get('name') for e in events if e.get('type')=='assistant' for c in content(e) if isinstance(c,dict) and c.get('type')=='tool_use'}
        if tools-{'StructuredOutput'}:raise RuntimeError('A game decision attempted a tool: '+', '.join(sorted(map(str,tools-{'StructuredOutput'}))))
        limits=[e.get('rate_limit_info') for e in events if e.get('type')=='rate_limit_event' and isinstance(e.get('rate_limit_info'),dict)]
        if limits:
            try:
                from eb_ai.transport.model_choice import record_usage
                record_usage(limits[-1])
            except OSError:pass
        result=next((e for e in reversed(events) if e.get('type')=='result'),None)
        if result is None:
            stderr=(call/('stderr'+suffix+'.txt')).read_text(errors='replace')[:500] if (call/('stderr'+suffix+'.txt')).exists() else ''
            if is_rate_limit_text(stderr) or any(l.get('status') in ('rejected','rate_limited') for l in limits):
                reset_at=_limit_reset_at(limits,stderr)
                raise ProviderLimitError('Claude game decision rate-limited (exit '+str(code)+'): '+stderr,provider='claude-code',model=owner.model,reset_at=reset_at)
            raise RuntimeError('Claude game decision returned no result (exit '+str(code)+'); see '+str(call/('stderr'+suffix+'.txt')))
        if result.get('subtype')=='error_max_structured_output_retries':
            if attempt<ATTEMPTS:continue
            notes=schema_notes(events)
            raise InvalidModelAnswer('The previous answer did not match the required plan schema after repeated attempts'+
                (' ('+' | '.join(notes)+')' if notes else '')+'. Return one valid plan with exact offered IDs and catalog targets.')
        if code or result.get('is_error'):
            message=str(result.get('result') or result.get('subtype'))[:500]
            if is_rate_limit_text(message) or any(l.get('status') in ('rejected','rate_limited') for l in limits):
                reset_at=_limit_reset_at(limits,message)
                raise ProviderLimitError('Claude game decision failed (exit '+str(code)+'): '+message,provider='claude-code',model=owner.model,reset_at=reset_at)
            raise RuntimeError('Claude game decision failed (exit '+str(code)+'): '+message)
        if result.get('permission_denials'):raise RuntimeError('A game decision attempted a tool')
        data=result.get('structured_output')
        if not isinstance(data,dict):raise RuntimeError('Claude game decision returned no structured output')
        text=json.dumps(data,separators=(',',':'),allow_nan=False)
        with (call/'plan.json').open('x') as answer:answer.write(text)
        usage=usage_of(result);usage['attempts']=attempt
        if limits:usage['rate_limit']=limits[-1]
        return text,usage
