import json
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timezone

from unittest.mock import patch
from eb_ai.runtime.resource_lease import (current_lease, require_free, GpuLeaseHeld, describe, is_private_lease,
                             yield_holder_for, acquire_low, GpuHubError)


class GpuLeaseTests(unittest.TestCase):
    def lease(self, state):
        directory = tempfile.TemporaryDirectory();self.addCleanup(directory.cleanup)
        path = Path(directory.name) / 'lease.json';path.write_text(json.dumps(state));return path

    def test_no_hub_or_no_holder_is_free(self):
        self.assertIsNone(current_lease(Path('/nonexistent/lease.json')))
        self.assertIsNone(current_lease(self.lease({'v': 1, 'holder': None, 'idle_deadline': None})))

    def test_a_current_lease_blocks_with_who_holds_it(self):
        holder = {'key': 'worker-a', 'label': 'Worker A', 'purpose': 'render job', 'since': '2026-12-17T17:10:08Z'}
        path = self.lease({'v': 1, 'holder': holder, 'idle_deadline': '2026-12-17T19:10:08Z'})
        now = datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc)
        self.assertEqual(current_lease(path, now), holder)
        path = self.lease({'v': 1, 'holder': holder, 'idle_deadline': '2099-01-01T00:00:00Z'})
        with self.assertRaises(GpuLeaseHeld) as raised:require_free(path)
        self.assertIn('Worker A', str(raised.exception));self.assertIn('render job', str(raised.exception))

    def test_a_lease_past_its_deadline_is_over_even_if_the_hub_is_down(self):
        path = self.lease({'v': 1, 'holder': {'key': 'worker-a', 'label': 'Worker A'}, 'idle_deadline': '2026-12-17T17:00:00Z'})
        self.assertIsNone(current_lease(path, datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc)))

    def test_a_reservation_counts_as_held(self):
        path = self.lease({'v': 1, 'holder': {'key': 'worker-b', 'label': 'Worker B', 'reserved': True}, 'idle_deadline': '2099-01-01T00:00:00Z'})
        self.assertIn('reserved', describe(current_lease(path)))

    def test_own_stale_low_priority_lease_may_be_renewed_but_others_block(self):
        own = {'key': 'eb-ai-private', 'label': 'EB AI private run', 'priority': 'low',
               'purpose': 'campaign', 'since': '2026-12-18T10:00:00Z'}
        own_path = self.lease({'v': 1, 'holder': own, 'idle_deadline': '2099-01-01T00:00:00Z'})
        self.assertTrue(is_private_lease(own))
        self.assertIsNone(require_free(own_path, allow_own=True))
        with self.assertRaises(GpuLeaseHeld):
            require_free(own_path)
        human = {'key': 'player-game', 'label': 'Interactive Player', 'priority': 'high',
                 'purpose': 'playing', 'since': '2026-12-18T10:00:00Z'}
        human_path = self.lease({'v': 1, 'holder': human, 'idle_deadline': '2099-01-01T00:00:00Z'})
        with self.assertRaises(GpuLeaseHeld):
            require_free(human_path, allow_own=True)

    def test_low_priority_acquire_sends_low_priority_and_requires_low_grant(self):
        calls = []
        def call(method, path, body=None, timeout=30):
            calls.append((method, path, body))
            return 200, {'granted': True, 'already_held': False,
                         'lease': {'key': 'eb-ai-private', 'priority': 'low', 'purpose': body['purpose']}}
        with patch('eb_ai.runtime.resource_lease.hub_call', side_effect=call):
            result = acquire_low('campaign', 'battle-ai private game')
        self.assertEqual(calls[0][0:2], ('POST', '/api/acquire'))
        self.assertEqual(calls[0][2]['priority'], 'low')
        self.assertEqual(result['lease']['priority'], 'low')
        with patch('eb_ai.runtime.resource_lease.hub_call', return_value=(200, {'lease': {'priority': 'high'}})):
            with self.assertRaises(GpuHubError):
                acquire_low('campaign', 'agent')
        with patch('eb_ai.runtime.resource_lease.hub_call', return_value=(409, {'holder': {'key': 'player-game', 'label': 'Interactive Player'}})):
            with self.assertRaises(GpuLeaseHeld):
                acquire_low('campaign', 'agent')

    def test_watcher_ignores_our_own_lease_and_yields_to_other_holders(self):
        record = {'gpu_lease': {'key_id': 'eb-ai-private', 'priority': 'low'}}
        own = {'key': 'eb-ai-private', 'label': 'EB AI private run', 'priority': 'low'}
        human = {'key': 'player-game', 'label': 'Interactive Player', 'priority': 'high'}
        self.assertIsNone(yield_holder_for(record, own))
        self.assertIsNone(yield_holder_for(record, None))
        self.assertEqual(yield_holder_for(record, human), human)
        self.assertEqual(yield_holder_for({}, human), human)


if __name__ == '__main__':
    unittest.main()
