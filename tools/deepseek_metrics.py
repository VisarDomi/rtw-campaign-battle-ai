#!/usr/bin/env python3
"""Summarize DeepSeek (OpenCode Go) game-decision speed/cost from retained sessions and
compare the measured throughput with OpenCode's live status promise.

Reads only existing records (campaign-controller receipts in SQLite stores, or older call
directories); makes no game or model call. The live status API is one read-only GET.

Usage: deepseek_metrics.py SESSION_OR_RUN_DIR ... [--json OUT]
"""
import argparse
import collections
import json
from pathlib import Path
import sqlite3
import statistics
import sys
import time
import urllib.request

STATUS_URL = 'https://status.opencode.ai/api/status'
MODEL_ID = 'deepseek-v4.1-flash'


def status_speed(timeout=10):
    try:
        req = urllib.request.Request(STATUS_URL, headers={'User-Agent': 'eb-ai/1.0'})
        with urllib.request.urlopen(req, timeout=timeout) as response:
            data = json.load(response)
    except Exception as error:
        return {'error': type(error).__name__ + ': ' + str(error)[:200]}
    out = {'fetched_at': time.time(), 'status': data.get('status'), 'updatedAt': data.get('updatedAt')}
    for component in data.get('components', []):
        for entry in component.get('breakdown') or []:
            if entry.get('id') != MODEL_ID:
                continue
            out[component.get('service')] = {'status': entry.get('status'), 'speed': entry.get('speed')}
    out['incidents'] = [{'name': x.get('name'), 'start': x.get('start'), 'end': x.get('end'),
                         'components': x.get('components')} for x in (data.get('incidents') or [])[:3]]
    return out


def receipts(run):
    run = Path(run)
    if not run.is_dir():
        return []
    controller = run / 'campaign-controller'
    store = controller / 'controller.sqlite'
    rows = []
    if store.exists():
        db = sqlite3.connect('file:' + str(store) + '?mode=ro', uri=True)
        try:
            rows = []
            for path, body in db.execute("select path,body from documents where path like '%receipt.json'"):
                record = json.loads(body)
                if isinstance(record, dict): record['_store_path'] = path
                rows.append(record)
        finally:
            db.close()
    else:
        for path in controller.glob('faction-*/**/receipt.json'):
            try:
                rows.append(json.loads(path.read_text()))
            except (OSError, ValueError):
                pass
    return rows


def summarize(run):
    rows = receipts(run)
    records = [r for r in rows if isinstance(r, dict)]
    phases = collections.Counter(r.get('phase') for r in records)
    validated = [r for r in records if r.get('phase') == 'validated']
    groups = collections.defaultdict(list)
    for r in records:
        groups[(r.get('model'), r.get('effort'))].append(r)

    def summarize_rows(items):
        vals = [r for r in items if r.get('phase') == 'validated']
        usages = [r.get('usage') or {} for r in vals]
        seconds = [r.get('seconds') for r in vals if isinstance(r.get('seconds'), (int, float))]
        request_seconds = [u.get('request_seconds') for u in usages if isinstance(u.get('request_seconds'), (int, float))]
        ttfts = [u.get('ttft_seconds') for u in usages if isinstance(u.get('ttft_seconds'), (int, float))]
        tps = [u.get('decode_tps') for u in usages if isinstance(u.get('decode_tps'), (int, float))]
        out_tokens = [u.get('output_tokens') or 0 for u in usages]
        reasoning = [u.get('reasoning_tokens') or 0 for u in usages]
        input_uncached = sum((u.get('input_tokens') or 0) for u in usages)
        cache_read = sum((u.get('cache_read_input_tokens') or 0) for u in usages)
        total_tokens = sum((u.get('output_tokens') or 0) + (u.get('reasoning_tokens') or 0) for u in usages)
        total = input_uncached + cache_read
        return {
            'calls': len(items),
            'phases': dict(collections.Counter(r.get('phase') for r in items)),
            'validated': len(vals),
            'median_seconds': round(statistics.median(seconds), 2) if seconds else None,
            'p90_seconds': round(sorted(seconds)[int(0.9 * (len(seconds) - 1))], 2) if seconds else None,
            'max_seconds': round(max(seconds), 2) if seconds else None,
            'median_request_seconds': round(statistics.median(request_seconds), 2) if request_seconds else None,
            'p90_request_seconds': round(sorted(request_seconds)[int(0.9 * (len(request_seconds) - 1))], 2) if request_seconds else None,
            'median_ttft_seconds': round(statistics.median(ttfts), 2) if ttfts else None,
            'median_decode_tps': round(statistics.median(tps), 1) if tps else None,
            'median_output_tokens': statistics.median(out_tokens) if out_tokens else None,
            'median_reasoning_tokens': statistics.median(reasoning) if reasoning else None,
            'total_input_uncached': input_uncached,
            'total_cache_read': cache_read,
            'cache_hit_pct': round(100 * cache_read / total, 1) if total else None,
            'total_output_tokens': sum(out_tokens),
            'total_reasoning_tokens': sum(reasoning),
            'list_cost_usd': round(sum((u.get('api_equivalent_usd') or u.get('cost') or 0) for u in usages), 5),
        }

    errors = collections.Counter()
    for r in records:
        if r.get('phase') == 'failed' and r.get('error'):
            errors[str(r['error']).split('\n', 1)[0][:180]] += 1
    by_kind = collections.defaultdict(list)
    for r in records:
        kind = 'battle' if str(r.get('_store_path', '')).startswith('battles/') else 'campaign'
        by_kind[kind].append(r)
    return {
        'run': str(run),
        'model': next((r.get('model') for r in records if r.get('model')), None),
        'effort': next((r.get('effort') for r in records if r.get('effort')), None),
        'calls': len(records),
        'phases': dict(phases),
        'all': summarize_rows(records),
        'by_kind': {kind: summarize_rows(items) for kind, items in sorted(by_kind.items())},
        'by_model_effort': {str(k): summarize_rows(v) for k, v in groups.items()},
        'failures': dict(errors.most_common(12)),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs', nargs='+', type=Path)
    parser.add_argument('--json', type=Path, help='write the full summary here')
    parser.add_argument('--no-status', action='store_true')
    args = parser.parse_args()
    result = {'v': 1, 'generated_at': time.time(), 'runs': [summarize(run) for run in args.runs]}
    if not args.no_status:
        result['opencode_status'] = status_speed()
    if args.json:
        args.json.write_text(json.dumps(result, indent=1) + '\n')
    print(json.dumps(result, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
