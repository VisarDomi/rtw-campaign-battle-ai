"""Optional shared GPU / resource lease coordination for preemptible AI sessions.

When an external HTTP+JSON lease coordinator is present on the host (configured via
``EB_GPU_LEASE_FILE``, ``EB_GPU_LEASE_URL`` / ``GPU_HUB_URL``, and ``EB_GPU_LEASE_KEY_FILE``),
private unattended AI sessions acquire a **low-priority** lease under a dedicated key
(default ``eb-ai-private``) before starting the game:

- Interactive higher-priority holders (e.g. a human playing the game) preempt low-priority
  background sessions immediately.
- A systemd keeper unit bound to the game process heartbeats the lease and releases it cleanly
  on stop.
- A yield watcher monitors the lease state file and stops the private game within ~1 s when
  another holder acquires the GPU, writing ``gpu-yield.json`` so the session can continue
  from its last verified checkpoint once the GPU is free.

If no lease state file exists on the host, coordination degrades gracefully to a no-op.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

LEASE_FILE = Path(os.environ.get('EB_GPU_LEASE_FILE', '/var/lib/gpu-hub/lease.json'))
POLL_SECONDS = 1.0
PRIVATE_KEY_ID = os.environ.get('EB_GPU_LEASE_KEY_ID', 'eb-ai-private')
PRIVATE_PRIORITY = 'low'
KEY_FILE = Path(os.environ.get('EB_GPU_LEASE_KEY_FILE') or Path.home() / '.config' / 'gpu-hub' / 'eb-ai-key')
HEARTBEAT_SECONDS = 300


class GpuHubError(RuntimeError):
    """Error communicating with the configured GPU lease coordinator."""


class GpuLeaseLost(GpuHubError):
    def __init__(self, message, status=None):
        self.status = status
        super().__init__(message)


class GpuLeaseHeld(RuntimeError):
    def __init__(self, holder):
        self.holder = holder
        super().__init__(
            'The shared GPU is currently leased to '
            + describe(holder)
            + '. Private AI sessions require a low-priority lease and do not start while '
            + 'another lease is active; wait until the GPU is free, then continue from checkpoint.'
        )


def parse(stamp):
    return datetime.fromisoformat(stamp.replace('Z', '+00:00')) if stamp else None


def current_lease(path=LEASE_FILE, now=None):
    """Return the active lease holder (or reservation), or None if unleased or unconfigured."""
    try:
        state = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    holder = state.get('holder')
    if not holder:
        return None
    deadline = parse(state.get('idle_deadline'))
    if deadline is not None and deadline <= (now or datetime.now(timezone.utc)):
        return None
    return holder


def is_private_lease(holder):
    return bool(holder and holder.get('key') == PRIVATE_KEY_ID and holder.get('priority') == PRIVATE_PRIORITY)


def describe(holder):
    who = holder.get('label') or holder.get('key') or '?'
    if holder.get('contact'):
        who += ' <' + holder['contact'] + '>'
    if holder.get('reserved'):
        return who + ' (reserved for them, next in line)'
    priority = '; priority: ' + str(holder.get('priority')) if holder.get('priority') not in (None, 'high') else ''
    return (
        who
        + ' (purpose: '
        + str(holder.get('purpose') or 'none given')
        + '; since '
        + str(holder.get('since'))
        + priority
        + ')'
    )


def require_free(path=LEASE_FILE, allow_own=False):
    holder = current_lease(path)
    if holder is not None and not (allow_own and is_private_lease(holder)):
        raise GpuLeaseHeld(holder)


def yield_holder_for(record, holder):
    """Return any foreign holder that should preempt this private run, or None."""
    if holder is None:
        return None
    own_key = (record.get('gpu_lease') or {}).get('key_id')
    if own_key is not None and holder.get('key') == own_key:
        return None
    return holder


def yield_record(run: Path):
    try:
        return json.loads((Path(run) / 'gpu-yield.json').read_text())
    except (OSError, ValueError):
        return None


def hub_url():
    return (os.environ.get('EB_GPU_LEASE_URL') or os.environ.get('GPU_HUB_URL') or 'http://127.0.0.1:4170').rstrip('/')


def _hub_key():
    try:
        value = KEY_FILE.read_text().strip()
    except OSError as error:
        raise GpuHubError(f'No GPU lease key at {KEY_FILE}: {error}') from error
    if not value:
        raise GpuHubError(f'Empty GPU lease key at {KEY_FILE}')
    return value


def hub_call(method, path, body=None, timeout=30):
    request = urllib.request.Request(
        hub_url() + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={'Authorization': 'Bearer ' + _hub_key(), 'Content-Type': 'application/json'},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b'{}')
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read() or b'{}')
        except ValueError:
            return error.code, {'error': f'HTTP {error.code}'}
    except (urllib.error.URLError, OSError) as error:
        raise GpuHubError(f'GPU lease coordinator unreachable at {hub_url()}: {error}') from error


def acquire_low(purpose, agent):
    """Acquire a low-priority lease for a private run. Any active lease raises GpuLeaseHeld."""
    status, data = hub_call(
        'POST',
        '/api/acquire',
        {'purpose': purpose, 'agent': agent, 'priority': PRIVATE_PRIORITY},
        timeout=150,
    )
    if status == 409:
        raise GpuLeaseHeld(data.get('holder') or {'label': data.get('error') or 'another holder'})
    if status != 200:
        raise GpuHubError('Lease coordinator refused low-priority lease: ' + str(data.get('error') or f'HTTP {status}'))
    lease = data.get('lease') or {}
    if lease.get('priority') != PRIVATE_PRIORITY:
        raise GpuHubError('Lease coordinator did not grant a low-priority lease: ' + json.dumps(lease))
    return data


def release_lease():
    try:
        status, data = hub_call('POST', '/api/release', {}, timeout=5)
    except GpuHubError as error:
        return {'released': False, 'error': str(error)}
    if status == 200:
        return {'released': True, 'detail': data.get('detail')}
    return {'released': False, 'status': status, 'error': data.get('error') or f'HTTP {status}'}


def release_if_held(key_id=PRIVATE_KEY_ID):
    holder = current_lease()
    if holder is None or (key_id and holder.get('key') != key_id):
        return {'released': False, 'detail': 'lease is not held by ' + str(key_id)}
    return release_lease()


def heartbeat():
    status, data = hub_call('POST', '/api/heartbeat', {}, timeout=10)
    if status == 200:
        return data
    raise GpuLeaseLost('GPU lease heartbeat refused: ' + str(data.get('error') or f'HTTP {status}'), status)


def hold(session: Path):
    """Keeper unit body: heartbeat the low-priority lease while the private game runs; release on stop."""
    record = json.loads(Path(session).read_text())
    lease = record.get('gpu_lease') or {}
    key_id = lease.get('key_id')
    if not key_id:
        print('No gpu_lease in session record; nothing to keep', flush=True)
        return 1
    stop = threading.Event()

    def stop_now(_signum, _frame):
        stop.set()

    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, stop_now)
    print(json.dumps({'phase': 'holding', 'key': key_id, 'priority': lease.get('priority'), 'unit': record['unit']}), flush=True)
    try:
        while not stop.is_set():
            try:
                data = heartbeat()
                print(json.dumps({'t': time.time(), 'heartbeat': True, 'idle_deadline': data.get('idle_deadline')}), flush=True)
            except GpuLeaseLost as error:
                print('GPU lease lost (' + str(error) + '); stopping the unleased private game', flush=True)
                subprocess.run(['systemctl', '--user', 'stop', '--no-block', record['unit']], check=False, timeout=10)
                return 1
            except GpuHubError as error:
                print('GPU lease heartbeat failed: ' + str(error), flush=True)
                if stop.wait(30):
                    break
                continue
            if stop.wait(HEARTBEAT_SECONDS):
                break
        return 0
    finally:
        result = release_lease()
        print(json.dumps({'phase': 'released', **result}), flush=True)


def watch(session: Path):
    """Watcher unit body: stop the bound private game when another holder acquires the GPU."""
    record = json.loads(Path(session).read_text())
    run = Path(record['run'])
    unit = record['unit']
    seen = None
    while True:
        try:
            stat = LEASE_FILE.stat()
            stamp = (stat.st_ino, stat.st_mtime_ns)
        except FileNotFoundError:
            stamp = None
        holder = current_lease() if stamp != seen else None
        seen = stamp
        foreign = yield_holder_for(record, holder)
        if foreign is not None:
            stopped_at = time.time()
            text = (
                'Stopped: the shared GPU was preempted by '
                + describe(foreign)
                + '. Private AI sessions hold a low-priority lease and yield immediately; '
                + 'continue from the last checkpoint when the GPU is free.'
            )
            from eb_ai.storage.receipt import atomic_json

            atomic_json(
                run / 'gpu-yield.json',
                {'v': 1, 'unit': unit, 'invocation': record.get('invocation'), 'holder': foreign, 'stopped_at': stopped_at, 'detail': text},
            )
            print(text, flush=True)
            subprocess.run(['systemctl', '--user', 'stop', '--no-block', unit], check=False)
            return 0
        time.sleep(POLL_SECONDS)


def _pythonpath_for(record):
    harness = Path(record.get('harness_source') or Path(__file__).resolve().parents[2])
    if (harness / 'src' / 'eb_ai').is_dir():
        return str(harness / 'src')
    return str(harness)


def attach(record):
    """Attach a systemd yield-watcher unit bound to the private game unit."""
    identifier = record['unit'].removeprefix('eb-ai-session-').removesuffix('.service')
    unit = 'eb-ai-gpu-yield-' + identifier + '.service'
    run = Path(record['run'])
    subprocess.run(
        [
            'systemd-run', '--user', '--quiet', '--collect', '--unit=' + unit, '--service-type=exec',
            '--property=BindsTo=' + record['unit'],
            '--property=After=' + record['unit'], '--property=TimeoutStopSec=10', '--property=MemoryMax=128M',
            '--property=StandardOutput=append:' + str(run / 'gpu-yield.log'),
            '--property=StandardError=append:' + str(run / 'gpu-yield.log'),
            '--setenv=PYTHONPATH=' + _pythonpath_for(record),
            sys.executable, '-B', '-m', 'eb_ai.runtime.resource_lease', 'watch', str(run / 'session.json'),
        ],
        check=True, timeout=15, capture_output=True, text=True,
    )
    return unit


def attach_lease(record):
    """Attach a systemd lease-keeper unit bound to the private game unit."""
    identifier = record['unit'].removeprefix('eb-ai-session-').removesuffix('.service')
    unit = 'eb-ai-gpu-lease-' + identifier + '.service'
    run = Path(record['run'])
    env = []
    for name in ('EB_GPU_LEASE_URL', 'GPU_HUB_URL', 'EB_GPU_LEASE_KEY_FILE', 'EB_GPU_LEASE_FILE'):
        if os.environ.get(name):
            env.append('--setenv=' + name + '=' + os.environ[name])
    subprocess.run(
        [
            'systemd-run', '--user', '--quiet', '--collect', '--unit=' + unit, '--service-type=exec',
            '--property=BindsTo=' + record['unit'],
            '--property=After=' + record['unit'], '--property=TimeoutStopSec=10', '--property=MemoryMax=128M',
            '--property=StandardOutput=append:' + str(run / 'gpu-lease.log'),
            '--property=StandardError=append:' + str(run / 'gpu-lease.log'),
            *env,
            '--setenv=PYTHONPATH=' + _pythonpath_for(record),
            sys.executable, '-B', '-m', 'eb_ai.runtime.resource_lease', 'hold', str(run / 'session.json'),
        ],
        check=True, timeout=15, capture_output=True, text=True,
    )
    return unit


if __name__ == '__main__':
    if sys.argv[1:2] == ['watch']:
        raise SystemExit(watch(Path(sys.argv[2])))
    if sys.argv[1:2] == ['hold']:
        raise SystemExit(hold(Path(sys.argv[2])))
    holder = current_lease()
    print(json.dumps({'lease_held': holder is not None, 'holder': holder}, indent=2))
