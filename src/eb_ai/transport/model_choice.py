"""The single model selection for private campaign decisions and their receipts.

Codex was logged out on 2026-11-09. On 2026-12-10 the user asked for the
fastest Claude option; the Haiku/Sonnet/Opus x low/medium/high matrix
(reports/model-effort-matrix.json) put Sonnet 5.5 / medium at a median 8 s
per campaign decision (5/5 valid, slowest 12 s) and 6 s per battle plan.
Campaign cost is almost all input, so effort mostly trades time, not money.
DeepSeek V4.1 Flash through OpenCode works ('provider/model' ids) but was
dropped on 2026-12-10: 268-641 s per large campaign decision. A model id
starting with ``claude-`` uses the Claude Code CLI on the user's
subscription; anything else uses Codex.
On 2026-12-16 the user set the order free DeepSeek V4.1 Flash (OpenCode Zen,
'opencode/' ids, no charge) -> the same model on the OpenCode Go plan -> Haiku.
The free tier refuses requests without OpenCode's tools ("Free usage limit
reached"), so opencode_transport keeps one never-runnable tool for it
(reports/opencode-free-deepseek.json).
"""
import json
import os
from pathlib import Path
import time

# Ordered provider priority (user, 2026-12-17): OpenCode Go non-fast DeepSeek
# V4.1 Flash ($10-for-$100 Go plan) first while it is tuned to playable speed
# and quality, then Claude Haiku 5.5 medium as the fast playable failover.
# When a provider hits its usage/rate limit, decisions fail over to the next
# provider in this list until the limit window resets (persisted in LIMITS_FILE,
# reboot-robust).
FREE_DEEPSEEK='opencode/deepseek-v4.1-flash-free'
GO_DEEPSEEK='opencode-go/deepseek-v4.1-flash'
PROVIDER_PRIORITY=(
    (GO_DEEPSEEK,'none'),
    ('claude-haiku-5-5','medium'),
)

# Campaign decisions: default is Priority 1 from PROVIDER_PRIORITY.
CAMPAIGN_MODEL,CAMPAIGN_EFFORT=PROVIDER_PRIORITY[0]
CAMPAIGN_LABEL='DeepSeek V4.1 Flash / none'
# Model presets for tools/run_campaign.py --model.
CAMPAIGN_PRESETS={
    'default':PROVIDER_PRIORITY[0],
    'deepseek':(GO_DEEPSEEK,'none'),
    'deepseek-none':(GO_DEEPSEEK,'none'),
    'free-high':(FREE_DEEPSEEK,'high'),
    'free-low':(FREE_DEEPSEEK,'low'),
    'deepseek-high':(GO_DEEPSEEK,'high'),
    'deepseek-low':(GO_DEEPSEEK,'low'),
    'cheap':('claude-haiku-5-5','medium'),
    'fast':('claude-sonnet-5-5','medium'),
}
# Battle commander default: Priority 1 from PROVIDER_PRIORITY.
BATTLE_MODEL,BATTLE_EFFORT=PROVIDER_PRIORITY[0]


USAGE_FILE=Path.home()/'.local/state/eb-ai/claude-usage.json'
LIMITS_FILE=Path.home()/'.local/state/eb-ai/provider-limits.json'
DEFAULT_LIMIT_COOLDOWN_SECONDS=900
NO_FAILOVER_ENV='EB_AI_NO_FAILOVER'
# User schedule (2026-11-09): Opus xhigh while the 5-hour window has more than
# 20% left, Sonnet medium while more than 10% is left, then Haiku low. Unknown
# usage falls back to Haiku.
# OFF by default since 2026-11-10: the first scheduled night exhausted the
# user's 5-hour limit. Turn it on only when the user asks for it.
SCHEDULE_ENABLED=False
SCHEDULE=((0.20,'claude-opus-5-5','xhigh'),(0.10,'claude-sonnet-5-5','medium'),(-1.0,'claude-haiku-5-5','low'))
TURN_BOUNDS={'claude-opus-5-5':900,'claude-sonnet-5-5':600,'claude-haiku-5-5':180,
             FREE_DEEPSEEK:420,GO_DEEPSEEK:420}

# List prices per 1M tokens (USD) for API-equivalent cost reporting when a
# subscription provider reports cost=0. OpenCode Go quota burn is also tracked
# via exact input/output/reasoning token totals.
OPENCODE_RATES_PER_M={
    FREE_DEEPSEEK:{'input':0.0,'output':0.0,'cache_read':0.0,'basis':'OpenCode Zen free tier (no charge)'},
    'opencode-go/deepseek-v4.1-flash':{'input':0.15,'output':0.60,'cache_read':0.003,'basis':'opencode-go/deepseek-v4.1-flash list rates (output+reasoning)'},
    'opencode-go/deepseek-v4-pro':{'input':0.66,'output':1.98,'cache_read':0.022,'basis':'opencode-go/deepseek-v4-pro list rates (output+reasoning)'},
}


def provider_of(model):
    """Quota bucket for a model id (models sharing a subscription window share a bucket)."""
    if '/' in model:return model.split('/',1)[0]
    return 'claude-code' if model.startswith('claude-') else 'codex'


def estimate_opencode_usd(model,usage):
    """API-equivalent USD for an OpenCode call when provider cost is 0 (subscription)."""
    reported=float((usage or {}).get('cost') or 0.0)
    if reported>0:return reported,'provider_reported'
    rates=OPENCODE_RATES_PER_M.get(model)
    if not rates:return 0.0,None
    inp=float((usage or {}).get('input_tokens') or 0)
    cache_read=float((usage or {}).get('cache_read_input_tokens') or 0)
    out=float((usage or {}).get('output_tokens') or 0)+float((usage or {}).get('reasoning_tokens') or 0)
    usd=(inp*rates['input']+cache_read*rates['cache_read']+out*rates['output'])/1_000_000.0
    return round(usd,6),rates['basis']


def _read_limits():
    try:
        data=json.loads(LIMITS_FILE.read_text())
        return data if isinstance(data,dict) else {}
    except (OSError,ValueError):return {}


def _write_limits(data):
    LIMITS_FILE.parent.mkdir(parents=True,exist_ok=True)
    temporary=LIMITS_FILE.with_name(LIMITS_FILE.name+'.'+str(os.getpid())+'.pending')
    temporary.write_text(json.dumps(data,indent=1))
    os.replace(temporary,LIMITS_FILE)


def claude_reset_at(now=None):
    """Earliest active Claude window reset timestamp when a window is exhausted."""
    now=time.time() if now is None else now
    try:windows=json.loads(USAGE_FILE.read_text()).get('windows') or {}
    except (OSError,ValueError,TypeError):return None
    resets=[float(w['resetsAt']) for w in windows.values()
            if isinstance(w,dict) and w.get('resetsAt') and float(w['resetsAt'])>now and float(w.get('utilization') or 0)>=0.99]
    return max(resets) if resets else None


def record_provider_limit(model,reason,reset_at=None,now=None):
    """Persist that this model's provider hit a rate/usage limit until reset_at."""
    now=time.time() if now is None else now
    provider=provider_of(model)
    if reset_at is None and provider=='claude-code':reset_at=claude_reset_at(now=now)
    if reset_at is None or reset_at<=now:reset_at=now+DEFAULT_LIMIT_COOLDOWN_SECONDS
    data=_read_limits()
    entry={'provider':provider,'model':model,'reason':str(reason)[:300],'limited_at':now,'reset_at':float(reset_at)}
    data[provider]=entry
    _write_limits(data)
    return entry


def clear_provider_limit(model_or_provider):
    provider=provider_of(model_or_provider) if ('/' in model_or_provider or model_or_provider.startswith(('claude-','gpt-'))) else model_or_provider
    data=_read_limits()
    if provider in data:
        del data[provider]
        _write_limits(data)


def active_limit(model,now=None):
    """Return the active persisted limit entry for model's provider, or None if available."""
    now=time.time() if now is None else now
    entry=_read_limits().get(provider_of(model))
    if not isinstance(entry,dict):return None
    if float(entry.get('reset_at') or 0)>now:return entry
    return None


def failover_allowed(flag=True):
    return bool(flag) and os.environ.get(NO_FAILOVER_ENV)!='1'


def provider_candidates(model,effort,*,allow_failover=True,now=None):
    """Return (available, limited) candidate lists of (model, effort) in priority order.

    When failover is disabled (pinned benchmark), returns only [(model, effort)].
    Otherwise starts with (model, effort) followed by any remaining providers in
    PROVIDER_PRIORITY whose backend shares the same schema format and has a CLI installed.
    """
    if not failover_allowed(allow_failover):return [(model,effort)],[]
    ordered=[(model,effort)]
    seen={provider_of(model)}
    primary_backend=backend(model)
    for cand_model,cand_effort in PROVIDER_PRIORITY:
        prov=provider_of(cand_model)
        if prov in seen:continue
        if (backend(cand_model)=='codex')!=(primary_backend=='codex'):continue
        if not binary(cand_model):continue
        ordered.append((cand_model,cand_effort));seen.add(prov)
    available,limited=[],[]
    for cand_model,cand_effort in ordered:
        limit=active_limit(cand_model,now=now)
        if limit is not None:limited.append((cand_model,cand_effort,limit))
        else:available.append((cand_model,cand_effort))
    return available,limited


def select_priority_model(model,effort,*,allow_failover=True,now=None):
    """First non-limited (model, effort) in priority order, or (model, effort) if all limited."""
    available,_=provider_candidates(model,effort,allow_failover=allow_failover,now=now)
    return available[0] if available else (model,effort)


def record_usage(limit,now=None):
    """Persist the latest subscription window state from a Claude CLI reply."""
    windows=(limit or {}).get('unifiedWindows') or {}
    if not windows:return
    USAGE_FILE.parent.mkdir(parents=True,exist_ok=True)
    temporary=USAGE_FILE.with_name(USAGE_FILE.name+'.'+str(os.getpid())+'.pending')
    temporary.write_text(json.dumps({'observed_at':time.time() if now is None else now,'windows':windows}))
    os.replace(temporary,USAGE_FILE)


def five_hour_remaining(now=None):
    now=time.time() if now is None else now
    try:window=json.loads(USAGE_FILE.read_text())['windows']['five_hour']
    except (OSError,ValueError,KeyError,TypeError):return None
    if window.get('resetsAt') and now>=window['resetsAt']:return 1.0
    utilization=window.get('utilization')
    return None if utilization is None else 1.0-float(utilization)


# A comparison run may name its own campaign model ('model:effort') for one
# driver process, e.g. run_campaign_turn.py --model claude-haiku-5-5:medium.
OVERRIDE_ENV='EB_AI_CAMPAIGN_MODEL'


def battle_choice():
    """Campaign battle commander model: the campaign run's model override if set, else BATTLE_MODEL."""
    return campaign_override() or (BATTLE_MODEL,BATTLE_EFFORT)


def campaign_override():
    value=os.environ.get(OVERRIDE_ENV)
    if not value:return None
    model,_,effort=value.partition(':')
    valid_model=model.startswith('claude-') or ('/' in model and all(model.split('/',1)))
    if not valid_model or effort not in ('none','low','medium','high','xhigh','max'):raise ValueError('Bad '+OVERRIDE_ENV+': '+value)
    return model,effort


def scheduled_campaign_model(now=None):
    remaining=five_hour_remaining(now)
    override=campaign_override()
    if override:
        model,effort=select_priority_model(override[0],override[1],now=now)
        return model,effort,remaining
    if not SCHEDULE_ENABLED:
        model,effort=select_priority_model(CAMPAIGN_MODEL,CAMPAIGN_EFFORT,now=now)
        return model,effort,remaining
    if remaining is None:return 'claude-haiku-5-5','low',None
    for floor,model,effort in SCHEDULE:
        if remaining>floor:return model,effort,remaining
    return 'claude-haiku-5-5','low',remaining


def request_timeout(model,effort):
    """Per-request bound: Opus xhigh measured 72-276 s on real campaign reports."""
    if model.startswith('claude-opus'):return 600 if effort in ('high','xhigh','max') else 300
    if model.startswith('claude-sonnet'):return 360 if effort in ('high','xhigh','max') else 240
    if backend(model)=='opencode':return 300 if effort in ('high','xhigh','max') else 180
    return 120


def side_models(text):
    """Parse 'model:effort,model:effort' for the two spectator sides (0, 1)."""
    sides=[]
    for item in text.split(','):
        model,_,effort=item.strip().partition(':')
        if not model or not effort:raise ValueError('Each side needs model:effort')
        sides.append((model,effort))
    if len(sides)!=2:raise ValueError('Exactly two sides required')
    return sides


def binary(model):
    import os,shutil
    if backend(model)=='codex':return shutil.which('codex')
    if backend(model)=='opencode':
        # A desktop-launched game may not carry nvm's PATH.
        fallback=os.path.expanduser('~/.nvm/current/bin/opencode')
        return shutil.which('opencode') or (fallback if os.access(fallback,os.X_OK) else None)
    # A desktop-launched game may not carry the login shell PATH.
    fallback=os.path.expanduser('~/.local/bin/claude')
    return shutil.which('claude') or (fallback if os.access(fallback,os.X_OK) else None)


def backend(model):
    """'provider/model' ids (e.g. opencode-go/deepseek-v4.1-flash) run through OpenCode."""
    if '/' in model:return 'opencode'
    return 'claude-code' if model.startswith('claude-') else 'codex'
