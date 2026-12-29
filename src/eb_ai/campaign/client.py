"""Invocation-bound campaign transport with durable, non-replayed requests."""
from __future__ import annotations
import asyncio
import json
import os
from pathlib import Path
import time
import uuid

from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import properties
from eb_ai.battle.unit_state import open_unit_reader
from eb_ai.campaign.terminal import CampaignTerminal,raise_if_terminal



# Requests that change no campaign state (reads, and stock UI navigation: selecting,
# opening and closing panels). They need no pending/received receipt: "no replay after
# a reboot" is about uncertain mutations, and a reboot ends the game that read anyway.
# Measured 2026-12-14: the two fsync'd receipts and the unit fence were 48 of 119 s of
# bridge request time per 20-faction round. Every other action keeps both receipts.
READ_ACTIONS=frozenset({'ui_state','cities','armies','characters','nearby_targets','vision','structures','diplomacy',
    'assassination_targets','sabotage_targets','leader_traits','construction_options','recruitment_options',
    'retraining_options','repair_options','tax_options','demolition_options','disband_options','garrison_move_options',
    'infrastructure_options','transport_inventory','save_status','encounter','native_city_options','peek_threats','siege_equipment',
    'all_city_extras','all_disband_options','human_diplomacy_requests','bribe_agent_quote',
    'diplomacy_model_status','diplomacy_state','diplomacy_policy_status',
    'select_city','select_character','open_city_details','open_construction','open_recruitment','open_repair',
    'close_city_panel','close_enemy_panel','close_diplomacy','close_exchange_panel'})
READ_FENCE_SECONDS=1.0
# A native (unmanaged) turn that shows the same dialog this long without an
# answer is waiting on it; fail with a receipt instead of holding the episode.
UNHANDLED_ENCOUNTER_SECONDS=120
NATIVE_TURN_POLL_SECONDS=0.05 # how often a native turn's dialogs are looked for

class CampaignTransportError(RuntimeError):pass


class CampaignClient:
    frame_waits=True # replies come once per pumped game frame (CampaignController.settle)
    def __init__(self, record, directory: Path):
        self.record = record
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        # Receipts, the message stream and timings live in one SQLite file (eb_ai/session_store.py).
        from eb_ai.storage.session_store import TransportStore
        self.store = TransportStore(directory)
        self.server = self.writer = self.handler = None
        self.pidfd = None
        self.unit_reader = None
        self.fenced_at = None
        self.fence_started_at = None
        self.fenced_state = None
        self.fence_lock = asyncio.Lock()
        self.bound_main_pid = None
        self.connected = asyncio.Event()
        self.failed = asyncio.Event()
        self.turns = asyncio.Queue()
        self.ready = asyncio.Queue()
        self.events = []
        self.agent_results = []
        self.guards = None
        self.agent_changed = asyncio.Event()
        self.agent_result_sequences = set()
        self.context = None
        self.pending = {}
        self.failure = None
        self.native_ready_supported = False
        self.private_bootstrap_supported = False
        self.vision_supported = False
        self.native_city_options_supported = False
        self.batch_options_supported = False
        self.encounter_roots_supported = False
        self.all_city_extras_v2 = False
        self.native_tax_supported = False
        self.native_disband_supported = False
        self.city_garrison_inventory_supported = False
        self.infrastructure_supported = False
        self.tax_supported = False
        self.garrison_supported = False
        self.diplomacy_supported = False
        self.disband_supported = False
        self.join_supported = False
        self.spy_supported = False
        self.assassination_supported = False
        self.sabotage_supported = False
        self.bribery_supported = False
        self.naval_movement_supported = False
        self.army_transport_supported = False
        self.leader_traits_supported = False
        self.heir_supported = False
        self.ipc_wakeup_supported = False
        self.hello = None
        self.battle_listener = None # campaign_battle.CampaignBattle routes battle messages here while one is fought
        self.model_diplomacy_supported = False
        self.mandatory_reports_supported = False
        self.model_controller_hold_supported = False
        self.model_city_policy_supported = False
        self.demolition_supported = False
        self.native_siege_maintain_supported = False
        self.peek_supported = False
        self.peek_threats_supported = False
        self.animation_speed_up_toggle_supported = False
        self.close_exchange_supported = False
        self.native_garrison_move_supported = False
        self.native_loot_occupy_supported = False
        self.siege_equipment_supported = False
        self.context_changed = asyncio.Event()
        self.turn_managed = {} # serial -> managed, from campaign_turn_ready (authoritative once control settles)
        self.ready_serials = set()
        self.campaign_state = None
        self.state_changed = asyncio.Event()
        self.autoresolves = []
        self.autoresolve_ready = asyncio.Event()
        self.autoresolve_ready.set()

    async def fence(self, *, max_age=0.0):
        """The exact bound game unit is still the one this connection serves. A read may reuse a
        check younger than max_age; a mutation always requires a live check that started at or
        after this call (concurrent mutations coalesce into one live check instead of serializing)."""
        requested=time.monotonic()
        if max_age and self.fenced_at is not None and requested-self.fenced_at<max_age:return self.fenced_state
        async with self.fence_lock:
            if max_age and self.fenced_at is not None and time.monotonic()-self.fenced_at<max_age:return self.fenced_state
            if not max_age and self.fenced_at is not None and self.fenced_at>=requested:
                return self.fenced_state
            return await self._fence()

    async def _fence(self):
        started=time.monotonic()
        state = await self.unit_reader.read() if self.unit_reader else properties(self.record['unit'])
        if state.get('ActiveState') != 'active' or state.get('InvocationID') != self.record['invocation'] or (
            self.bound_main_pid is not None and state.get('MainPID')!=self.bound_main_pid):
            self.fence_started_at=None;self.fenced_at=None
            raise RuntimeError('The exact bound campaign game is no longer active')
        self.fence_started_at=started;self.fenced_at=time.monotonic();self.fenced_state=state
        return state

    def log(self, direction, message):
        if self.store is not None:self.store.stream(direction, time.time(), message)

    def fail(self, error):
        if self.failure is None:
            # Do not put a caught exception with a live handler traceback into
            # another task. Consumers may clear its frames while this handler
            # is still unwinding/closing the connection.
            self.failure = CampaignTerminal(error.observation) if isinstance(error,CampaignTerminal) else CampaignTransportError(type(error).__name__ + ': ' + str(error))
            if getattr(error,'evidence',None) is not None:self.failure.evidence=error.evidence;self.failure.what=error.what
            self.connected.set()
            self.failed.set()
            self.state_changed.set()
            self.turns.put_nowait(None)
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(CampaignTerminal(self.failure.observation) if isinstance(self.failure,CampaignTerminal) else CampaignTransportError(str(self.failure)))

    async def __aenter__(self):
        loop = asyncio.get_running_loop()
        def exited():
            if self.pidfd is None:return
            loop.remove_reader(self.pidfd)
            self.fail(RuntimeError('The bound game exited; pending mutations must not be replayed'))
        try:
            state = await self.fence()
            self.pidfd = os.pidfd_open(int(state['MainPID']))
            self.bound_main_pid=state['MainPID']
            loop.add_reader(self.pidfd, exited)
            self.unit_reader=await open_unit_reader(self.record['unit'])
            await self.fence()
            self.server = await asyncio.start_server(self.accept, '127.0.0.1', self.record['port'], limit=1024*1024)
            atomic_json(self.directory / 'transport.json', {'phase': 'listening', 'unit': self.record['unit'],
                'invocation': self.record['invocation'], 'replay_on_recovery': False, 'pid': os.getpid()})
            return self
        except BaseException:
            await self.close()
            raise

    async def accept(self, reader, writer):
        if self.writer is not None:
            writer.close()
            await writer.wait_closed()
            return
        self.writer = writer
        self.handler = asyncio.current_task()
        try:
            while line := await reader.readline():
                message = json.loads(line)
                self.log('received_at', message)
                kind = message.get('type')
                if self.battle_listener is not None and kind != 'hello' and not str(kind).startswith('campaign'):
                    await self.battle_listener(message)
                if kind == 'hello':
                    self.hello = message
                    if message.get('game') != 'eb-alexander':
                        raise RuntimeError('Unexpected native campaign peer')
                    self.native_ready_supported = message.get('campaign_turn_ready_supported') is True
                    self.private_bootstrap_supported = message.get('private_bootstrap_supported') is True
                    self.vision_supported = message.get('campaign_vision_supported') is True
                    self.native_city_options_supported = message.get('campaign_native_city_options_supported') is True
                    self.batch_options_supported = message.get('campaign_batch_options_supported') is True
                    self.encounter_roots_supported = message.get('campaign_encounter_roots_supported') is True
                    self.all_city_extras_v2 = message.get('campaign_all_city_extras_v2') is True
                    self.native_tax_supported = message.get('campaign_native_tax_supported') is True
                    self.native_disband_supported = message.get('campaign_native_disband_supported') is True
                    self.city_garrison_inventory_supported = message.get('city_garrison_inventory_supported') is True
                    self.infrastructure_supported = message.get('campaign_infrastructure_supported') is True
                    self.tax_supported = message.get('campaign_tax_supported') is True
                    self.garrison_supported = message.get('campaign_garrison_supported') is True
                    self.diplomacy_supported = message.get('campaign_diplomacy_supported') is True
                    self.disband_supported = message.get('campaign_disband_supported') is True
                    self.join_supported = message.get('campaign_join_supported') is True
                    self.spy_supported = message.get('campaign_spy_supported') is True
                    self.assassination_supported = message.get('campaign_assassination_supported') is True
                    self.sabotage_supported = message.get('campaign_sabotage_supported') is True
                    self.bribery_supported = message.get('campaign_bribery_supported') is True
                    self.naval_movement_supported = message.get('campaign_naval_movement_supported') is True
                    self.army_transport_supported = message.get('campaign_army_transport_supported') is True
                    self.leader_traits_supported = message.get('campaign_leader_traits_supported') is True
                    self.heir_supported = message.get('campaign_heir_supported') is True
                    self.ipc_wakeup_supported = message.get('ipc_wakeup_supported') is True
                    self.model_diplomacy_supported = message.get('campaign_model_diplomacy_supported') is True
                    self.mandatory_reports_supported = message.get('campaign_mandatory_reports_supported') is True
                    self.model_controller_hold_supported = message.get('campaign_model_controller_hold_supported') is True
                    self.model_city_policy_supported = message.get('campaign_model_city_policy_supported') is True
                    self.demolition_supported = message.get('campaign_demolition_supported') is True
                    self.native_siege_maintain_supported = message.get('campaign_native_siege_maintain_supported') is True
                    self.peek_supported = message.get('campaign_peek_supported') is True
                    self.peek_threats_supported = message.get('campaign_peek_threats_supported') is True
                    self.animation_speed_up_toggle_supported = message.get('campaign_animation_speed_up_toggle') is True
                    self.close_exchange_supported = message.get('campaign_close_exchange_panel') is True
                    self.native_garrison_move_supported = message.get('campaign_native_garrison_move') is True
                    self.native_loot_occupy_supported = message.get('campaign_native_loot_occupy') is True
                    self.siege_equipment_supported = message.get('campaign_siege_equipment') is True
                    self.connected.set()
                elif kind == 'campaign_faction_start':
                    # The bridge's engine guards (peek-v85): the null AI record write has a known root cause and is
                    # only counted; the capture guard is a backstop whose cause was fixed (peek-v82), so a firing is
                    # an unknown state and ends the run.
                    guards=message.get('guards') or {}
                    if guards.get('capture_null_skips',0)>(self.guards or {}).get('capture_null_skips',0):
                        from eb_ai.campaign.anomaly import UnexplainedStop
                        raise UnexplainedStop('The capture guard skipped a capture of a null settlement (native.log "capture guard")',
                                              {'guards':guards,'faction_start':{k:message.get(k) for k in ('faction','turn','serial')}})
                    self.guards = guards or self.guards
                    self.context = message
                    self.events.append(message);self.context_changed.set()
                elif kind == 'campaign_state':
                    self.campaign_state = message
                    self.state_changed.set()
                elif kind == 'campaign_control' and message.get('action') == 'take-npc' and message.get('ok'):
                    if not self.context or self.context['faction'] != message['faction']:
                        raise RuntimeError('NPC handoff has no matching native turn event')
                    if not self.native_ready_supported:self.turns.put_nowait(dict(self.context))
                elif kind == 'campaign_turn_ready':
                    self.events.append(message);self.turn_managed[message['serial']]=bool(message.get('managed'))
                    if message['serial'] in self.ready_serials:continue
                    self.ready_serials.add(message['serial'])
                    self.ready.put_nowait(message)
                    if message.get('managed'):
                        if not self.context or self.context['serial'] != message['serial'] or self.context['faction'] != message['faction']:
                            raise RuntimeError('Ready NPC turn has no exact native boundary')
                        self.turns.put_nowait({**self.context, **message})
                elif kind == 'campaign_agent_result':
                    key=(message.get('mission'),message.get('sequence'))
                    if key in self.agent_result_sequences:continue
                    self.agent_result_sequences.add(key)
                    path=self.directory/'agent-results'/f"{message['mission']}-{message['sequence']:06d}.json"
                    atomic_json(path,{'unit':self.record['unit'],'invocation':self.record['invocation'],'native':message})
                    self.agent_results.append(message);self.events.append(message);self.agent_changed.set()
                elif kind == 'campaign_api_unavailable':
                    raise RuntimeError(message.get('reason', 'Campaign dispatcher unavailable'))
                request = message.get('request')
                if request in self.pending and not self.pending[request].done():
                    self.pending[request].set_result(message)
            raise EOFError('Native campaign bridge disconnected')
        except asyncio.CancelledError:
            raise
        except BaseException as error:
            self.fail(error)
        finally:
            writer.close()
            await writer.wait_closed()

    async def wait_turn(self, timeout):
        await asyncio.wait_for(self.connected.wait(), timeout)
        if self.failure:
            raise self.failure
        context = await asyncio.wait_for(self.turns.get(), timeout)
        if context is None:
            raise self.failure or RuntimeError('Campaign transport closed')
        return context

    async def advanced_from(self,serial):
        """Return once a faction start with another serial has arrived."""
        while not (self.context and self.context.get('serial')!=serial):
            self.context_changed.clear()
            if self.context and self.context.get('serial')!=serial:break
            await self.context_changed.wait()
        return self.context

    async def request_or_advance(self,context,action,**arguments):
        """A read sent while the turn hands over is answered only after the next faction is ready:
        return None as soon as the next faction starts instead of waiting for that late reply."""
        read=asyncio.create_task(self.request(context,action,**arguments))
        moved=asyncio.create_task(self.advanced_from(context['serial']))
        done,_=await asyncio.wait({read,moved},return_when=asyncio.FIRST_COMPLETED)
        if read in done:
            moved.cancel();await asyncio.gather(moved,return_exceptions=True)
            return read.result()
        read.cancel();await asyncio.gather(read,return_exceptions=True)
        return None

    async def autoresolve_unmanaged_battles(self):
        """Only battle resolution; human strategy/End Turn remain untouched."""
        if not(self.record.get('autoresolve_all') or self.record.get('reject_player_family')):
            return
        stuck=None
        try:
            while True:
                await self.autoresolve_ready.wait()
                # The bridge pushes campaign_state once a second. During a native turn (the latest state
                # unmanaged and of the current faction start) poll every ~50 ms instead, so a battle or
                # dialog in Eleutheroi's turn is answered at once, not at the next push.
                current = self.campaign_state
                native_now = bool(current and self.turn_managed.get(current.get('serial')) is False and self.context and current.get('serial')==self.context.get('serial'))
                if native_now:
                    try:await asyncio.wait_for(self.state_changed.wait(),NATIVE_TURN_POLL_SECONDS)
                    except TimeoutError:pass
                else:await self.state_changed.wait()
                await self.autoresolve_ready.wait()
                self.state_changed.clear()
                if self.failure:raise self.failure
                context = self.campaign_state
                if not context or context.get('managed'):
                    continue
                if self.context and context.get('serial')!=self.context.get('serial'):
                    continue
                # A model faction's turn reads unmanaged in the status push until the harness takes it:
                # act only on turns whose ready event says unmanaged (2026-12-14: a model turn's siege
                # scroll was answered twice, by the controller and by this loop).
                if self.turn_managed and self.turn_managed.get(context.get('serial')) is not False:
                    continue
                encounter = await self.request(context, 'encounter', require_ok=False)
                if not encounter.get('ok'):
                    continue
                raise_if_terminal(encounter)
                if 'player_family_reject' in encounter['choices']:
                    reply=await self.request(context,'encounter_choice',choice='player_family_reject',require_ok=False)
                elif encounter.get('test_notification'):
                    notification=encounter['test_notification']
                    reply=await self.request(context,'acknowledge_test_notification',**notification,require_ok=False)
                    reply={**reply,'notification':notification}
                elif (report:=encounter.get('pending_test_report')) and report.get('can_open'):
                    reply=await self.request(context,'open_test_report',identity=report['identity'],event_type=report['event_type'],require_ok=False)
                    reply={**reply,'opened_report':report}
                elif 'prebattle_auto_resolve_button' in encounter['choices']:
                    reply = await self.request(context, 'autoresolve', timeout=60, require_ok=False)
                elif 'post_battle_confirm' in encounter['choices']:
                    reply = await self.request(context, 'encounter_choice',choice='post_battle_confirm',timeout=60,require_ok=False)
                elif 'loot_settlement_occupy_button' in encounter['choices'] and self.native_loot_occupy_supported:
                    # A settlement the local faction besieged fell during a native turn: occupy, as for every capture.
                    reply = await self.request(context, 'encounter_choice',choice='loot_settlement_occupy_button',require_ok=False)
                elif 'siege_maintain_button' in encounter['choices'] and self.native_siege_maintain_supported:
                    # The local faction's siege scroll during a native turn:
                    # keep the siege as it is, the passive answer.
                    reply = await self.request(context, 'encounter_choice',choice='siege_maintain_button',require_ok=False)
                else:
                    choices=tuple(encounter['choices'])
                    if not choices:
                        stuck=None;continue
                    key=(context['serial'],choices)
                    if not stuck or stuck[0]!=key:stuck=(key,time.monotonic())
                    elif time.monotonic()-stuck[1]>UNHANDLED_ENCOUNTER_SECONDS:
                        atomic_json(self.directory/'unhandled-encounter.json',{'context':context,'encounter':encounter,
                            'seconds':time.monotonic()-stuck[1],'unit':self.record['unit'],'invocation':self.record['invocation']})
                        raise RuntimeError('Native turn waits on an unhandled encounter: '+', '.join(choices))
                    continue
                stuck=None
                self.autoresolves.append({'context': context, 'reply': reply})
                atomic_json(self.directory / 'unmanaged-autoresolve.json', {'attempts': self.autoresolves,
                    'strategic_player_orders_issued': 0, 'automatic_player_end_turns': 0})
        except asyncio.CancelledError:raise
        except BaseException as error:
            self.fail(error);raise

    async def request(self, context, action, *, timeout=15, require_ok=True, **arguments):
        began=time.monotonic()
        if self.failure:
            raise self.failure
        read=action in READ_ACTIONS
        await self.fence(max_age=READ_FENCE_SECONDS if read else 0.0)
        fenced=time.monotonic()
        await asyncio.wait_for(self.connected.wait(), timeout)
        if not self.writer or self.failure:
            raise self.failure or RuntimeError('Native campaign peer is not connected')
        request = uuid.uuid4().hex
        message = {'type': 'campaign_request', 'request': request, 'faction': context['faction'],
                   'turn': context['turn'], 'serial': context['serial'], 'action': action, **arguments}
        # A reboot after send but before reply leaves "pending" evidence. A new
        # process never resends it: native in-memory replay receipts may be gone.
        pending_began=time.monotonic()
        if not read:
            self.store.pending(message, unit=self.record['unit'], invocation=self.record['invocation'], sent_at=time.time())
        pending_ended=time.monotonic();sent=received=stored=None
        future = asyncio.get_running_loop().create_future()
        self.pending[request] = future
        try:
            self.log('sent_at', message)
            sent=time.monotonic()
            self.writer.write((json.dumps(message) + '\n').encode())
            await self.writer.drain()
            reply = await asyncio.wait_for(future, timeout)
            received=time.monotonic()
            if not read:
                self.store.received(request, reply, received_at=time.time())
            stored=time.monotonic()
            if require_ok and reply.get('ok') is not True:
                raise RuntimeError('Native ' + action + ' refused: ' + str(reply.get('reason')))
            return reply
        finally:
            self.pending.pop(request, None)
            ended=time.monotonic();metrics={'request':request,'action':action,'faction':context['faction'],
                'turn':context['turn'],'serial':context['serial'],'seconds':ended-began,
                'fence_seconds':fenced-began,'pending_receipt_seconds':pending_ended-pending_began,
                'native_wait_seconds':received-sent if received is not None else None,
                'received_receipt_seconds':stored-received if stored is not None else None,
                'reply_received':received is not None,'read':read}
            if self.store is not None:self.store.timing(metrics)

    async def close(self):
        if self.server:
            self.server.close()
        if self.writer:
            self.writer.close()
            await asyncio.wait_for(self.writer.wait_closed(), 5)
        if self.handler and self.handler is not asyncio.current_task():
            self.handler.cancel()
            await asyncio.gather(self.handler, return_exceptions=True)
        if self.server:
            await asyncio.wait_for(self.server.wait_closed(), 5)
        if self.pidfd is not None:
            asyncio.get_running_loop().remove_reader(self.pidfd)
            os.close(self.pidfd)
            self.pidfd = None
        if self.store is not None:
            store,self.store=self.store,None
            store.close()
        if self.unit_reader:
            reader,self.unit_reader=self.unit_reader,None
            await reader.close()

    async def __aexit__(self, *exception):
        await self.close()
