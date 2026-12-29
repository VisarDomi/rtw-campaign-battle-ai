#!/usr/bin/env python3
"""Qualify one stock demolition in a disposable, owned campaign; no model orders."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src'))
from eb_ai.campaign.bootstrap import load_campaign
from eb_ai.campaign.client import CampaignClient
from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.transport import census
from eb_ai.campaign.validation import end_human_turn
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.session import ROOT, start, stop
from campaign_probe_memory import city_buildings, owned_memory


async def run(args):
    record = start(ROOT/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe', args.dll,
        seconds=600, control=False, port=7778, mode='sp', campaign_observe=True,
        campaign_factions='all-npc', autoresolve_all=True, test_human_turns=1,
        reject_player_family=True,prepared_runtime=args.prepared_runtime)
    case = Path(record['run'])
    binding = ROOT/'runtime/battle-ai/demolition-probe-start.json'
    atomic_json(binding, record)
    result = {'phase':'running', 'model_calls':0, 'fixture_only':True,
              'natural_progress':False, 'normal_game_modified':False}
    receipt = case/'demolition-probe.json'
    atomic_json(receipt, result)
    print(json.dumps({'case':str(case)}), flush=True)
    auto = None
    try:
        with (case/'mutable/EB/saves/AI_demolition.sav').open('xb') as stream:
            stream.write(args.seed.read_bytes())
        async with asyncio.timeout(480), CampaignClient(record, case/'campaign-transport') as client:
            auto = asyncio.create_task(client.autoresolve_unmanaged_battles())
            await load_campaign(client, binding, 'AI_demolition.sav', ROOT/'battle-ai/tools/start_campaign.py')
            while not client.campaign_state:
                await asyncio.sleep(.1)
            initial = client.campaign_state
            await end_human_turn(client, human=initial['faction'], turn=initial['turn'],
                expected_count=1, limit=1, receipt_path=case/'blocked-player-end.json')
            controller = CampaignController(client, case/'probe-controller', turn_seconds=120)
            while True:
                context = await asyncio.wait_for(client.ready.get(), 120)
                if not context.get('managed'):
                    continue
                await controller.settle_encounter(context)
                await controller.await_interactive_map(context)
                if context['faction'] == 14:
                    break
                await controller.execute(context, {'kind':'end_turn'})
            cities = (await client.request(context, 'cities'))['cities']
            choice = None
            for city in cities:
                quotes = await client.request(context, 'demolition_options', city=city['id'])
                if quotes.get('execution_admitted') is not client.demolition_supported:
                    raise RuntimeError('Demolition admission differs from the exact native capability')
                options = [q for q in quotes['options'] if q['native_can_demolish'] and q['level'] == 0]
                if options:
                    choice = city, min(options, key=lambda q:q['native_refund'])
                    break
            if not choice:
                raise RuntimeError('No native-demolishable level-zero building in the exact fixture')
            city, quote = choice
            target = {'faction':context['faction'], 'id':city['id'], 'identity':city['identity']}
            before = city_buildings(record, context, target)
            troops = census((await client.request(context, 'armies'))['armies'])
            with owned_memory(record, context) as (_, u, campaign):
                faction = u(campaign+0x1bc+4*context['faction'])
                cash = u(faction+0x508)
            await client.request(context, 'select_city', city=city['id'])
            await asyncio.sleep(.25)
            # A stale lifetime binding must be refused without any command.
            parameters = dict(city=city['id'], city_identity=city['identity'],
                identity=quote['identity'], building=quote['type'], level=quote['level'],
                refund=quote['native_refund'], native_ref_sha256='0'*64)
            refusal = await client.request(context, 'probe_demolish_building', **parameters, require_ok=False)
            if refusal.get('ok') or refusal.get('invoked') or city_buildings(record, context, target) != before:
                raise RuntimeError('Stale lifetime demolition was not refused without a building change')
            parameters['native_ref_sha256'] = quote['native_ref_sha256']
            result.update(context=context, city=target, quote=quote, before=before,
                          balance_before=cash, stale_refusal=refusal)
            atomic_json(receipt, result)
            if args.through_host:
                result['request'] = await controller.execute(context, {'kind':'demolish',
                    'city_identity':city['identity'], 'city_name':city['name'], 'quote':quote})
                if not result['request'].get('demolition_completed'):
                    raise RuntimeError('Model host did not verify the native demolition endpoint')
            else:
                result['request'] = await client.request(context, 'probe_demolish_building', **parameters)
            atomic_json(receipt, result)
            async with asyncio.timeout(15):
                while True:
                    after = city_buildings(record, context, target)
                    if not any(b['identity'] == quote['identity'] for b in after):
                        break
                    await asyncio.sleep(.1)
            expected = [b for b in before if b['identity'] != quote['identity']]
            with owned_memory(record, context) as (_, u, campaign):
                faction = u(campaign+0x1bc+4*context['faction'])
                after_cash = u(faction+0x508)
            if after != expected or after_cash-cash != quote['native_refund']:
                raise RuntimeError('Native demolition differed from exact removal/refund quote')
            if census((await client.request(context, 'armies'))['armies']) != troops:
                raise RuntimeError('Demolition changed owned unit identities or soldier counts')
            observed_city = next(c for c in (await client.request(context, 'cities'))['cities'] if c['identity'] == city['identity'])
            if any(b['type'] == quote['type'] for b in observed_city['buildings']):
                raise RuntimeError('Model-visible city observation retained the demolished building')
            result.update(phase='passed-scoped', after=after, balance_after=after_cash,
                exact_native_refund=True, exact_single_building_removed=True,
                owned_troop_census_conserved=True, model_admission=client.demolition_supported,
                through_model_host=args.through_host)
    except BaseException as error:
        result.update(phase='failed', error=type(error).__name__+': '+str(error))
    finally:
        if auto:
            auto.cancel()
            await asyncio.gather(auto, return_exceptions=True)
        result['cleanup_confirmed'] = stop(expected_unit=record['unit'],
            expected_invocation=record['invocation'])['cleanup_confirmed']
        atomic_json(receipt, result)
        print(json.dumps({k:result.get(k) for k in ('phase','error','cleanup_confirmed')}), flush=True)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed', type=Path, required=True)
    parser.add_argument('--dll', type=Path, required=True)
    parser.add_argument('--through-host', action='store_true', help='Qualify the exact model action adapter plus independent native effects')
    parser.add_argument('--prepared-runtime',type=Path,help='Qualify one manifest-expanded read-only runtime with private overrides')
    result = asyncio.run(run(parser.parse_args()))
    sys.exit(0 if result['phase'] == 'passed-scoped' and result['cleanup_confirmed'] else 1)
