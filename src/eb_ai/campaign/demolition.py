"""Private level-zero demolition with current native lifetime/refund admission."""
import asyncio,collections,json

from eb_ai.campaign.transport import census


def offer_actions(city, packet, offer):
    if not packet.get('execution_admitted') or packet['city_identity'] != city['identity']:
        return
    for quote in packet['options']:
        if not quote['native_can_demolish'] or quote['level'] != 0:
            continue
        offer('demolish', 'Remove '+quote['type']+' from '+city['name'],
            {'city_identity':city['identity'], 'city_name':city['name'], 'quote':quote},
            city=city['name'], cost=0, refund=quote['native_refund'],
            consequence='Permanently removes this entire level-zero building and its benefits. Use only for a deliberate strategic reason; the refund is unavailable until removal is verified.')


async def execute(controller, context, action):
    cities = await controller.rpc(context, 'cities')
    city = next((c for c in cities['cities'] if c['identity'] == action['city_identity']), None)
    if city is None:
        return {'ok':False,'invoked':False,'reason':'Demolition settlement ownership changed; replan'}
    packet = await controller.rpc(context, 'demolition_options', city=city['id'])
    quote = next((q for q in packet['options'] if q == action['quote']), None)
    if not packet.get('execution_admitted') or not quote or not quote['native_can_demolish'] or quote['level'] != 0:
        return {'ok':False,'invoked':False,'reason':'Native demolition building lifetime, level or refund changed; no order issued'}
    removed = [b for b in city['buildings'] if b['type'] == quote['type'] and b['level'] == 0]
    if len(removed) != 1:
        raise RuntimeError('Quoted demolition building is not unique in the owned city observation')
    expected = [b for b in city['buildings'] if b != removed[0]]
    before_queues=city.get('queues') if isinstance(city.get('queues'),dict) else {}
    def queue_counts(queues):
        out={}
        for kind in ('construction','recruitment'):
            out[kind]=collections.Counter(
                json.dumps(item,sort_keys=True,separators=(',',':')) for item in (queues.get(kind) or []) if isinstance(item,dict))
        return out
    before_counts=queue_counts(before_queues)
    troops = census((await controller.rpc(context, 'armies'))['armies'])
    await controller.rpc(context, 'select_city', city=city['id'])
    if hasattr(controller, 'settle'):await controller.settle(context, .1)
    else:await asyncio.sleep(.1)
    reply = await controller.client.request(context, 'probe_demolish_building',
        city=city['id'], city_identity=city['identity'], identity=quote['identity'],
        building=quote['type'], level=quote['level'], refund=quote['native_refund'],
        native_ref_sha256=quote['native_ref_sha256'], require_ok=False)
    if not reply.get('ok'):
        if reply.get('invoked'):
            raise RuntimeError('Native demolition has an uncertain effect; no replay')
        return reply
    async with asyncio.timeout(15):
        while True:
            after = await controller.rpc(context, 'cities')
            current = next((c for c in after['cities'] if c['identity'] == city['identity']), None)
            if current is None:
                raise RuntimeError('Issued demolition lost its settlement owner; no replay')
            if not any(b['type'] == quote['type'] for b in current['buildings']):
                if current['buildings'] != expected:
                    raise RuntimeError('Demolition changed other buildings; no replay')
                # Removing a prerequisite building makes the stock engine cancel queued orders in that
                # settlement and refund their paid quote (2026-12-18, v15g: removing Barracks_T after
                # queuing eastern missile shubanfradakshana refunded 569 with the 300 demolition refund).
                # Account for exact cancelled queue quotes and reject any other queue/money change.
                after_queues=current.get('queues') if isinstance(current.get('queues'),dict) else {}
                after_counts=queue_counts(after_queues)
                cancelled=[]
                for kind in ('construction','recruitment'):
                    added=after_counts[kind]-before_counts[kind]
                    if added:raise RuntimeError('Demolition added or changed settlement queue entries unexpectedly: '+kind+' '+str(list(added))[:300]+'; no replay')
                    for encoded,count in (before_counts[kind]-after_counts[kind]).items():
                        item=json.loads(encoded);cost=item.get('original_quote_cost')
                        if type(cost) is not int or cost<0:
                            raise RuntimeError('Demolition cancelled a queue item without an exact paid quote: '+encoded[:300]+'; no replay')
                        # Native 0x5d324c -> 0x5d1164 revalidates settlement queues after demolition:
                        # - Loop 1 (construction queue, 0x5d74fc -> 0x5d7474) discards ANY invalidated
                        #   construction entry with 0 cash refund (both the demolished building's own
                        #   upgrade, v15p Pella, and prerequisite-dependent builds like smith after
                        #   demolishing market, ds-none-perf-5r-v1 Nisa).
                        # - Loop 2 (recruitment queue, 0x5dad70) always refunds +cost to the treasury
                        #   (v15g removing Barracks_T refunded 569 for queued eastern missile).
                        refund=0 if kind=='construction' else cost
                        for _ in range(count):
                            entry={'queue':kind,'item':item,'quoted_cost':cost,'refund':refund}
                            if kind=='construction':entry['note']='invalidated construction queue entry discarded by native demolition (0x5d1164 -> 0x5d74fc) without a cash refund'
                            cancelled.append(entry)
                queue_refund=sum(entry['refund'] for entry in cancelled)
                expected_balance=cities['money']+quote['native_refund']+queue_refund
                if after['money'] != expected_balance:
                    raise RuntimeError('Demolition changed the balance by '+str(after['money']-cities['money'])
                        +' instead of the exact native refund '+str(quote['native_refund'])+' plus cancelled queue refunds '+str(queue_refund)
                        +' (cancelled '+str(cancelled)[:400]+'); no replay')
                if census((await controller.rpc(context, 'armies'))['armies']) != troops:
                    raise RuntimeError('Demolition changed owned troops; no replay')
                await controller.await_interactive_map(context)
                result={**reply, 'demolition_completed':True, 'removed_building':quote['type'],
                        'native_refund_verified':quote['native_refund'], 'actor_balance_after':after['money'],
                        'owned_troop_census_conserved':True}
                if cancelled:result.update(cancelled_queue_refund=queue_refund,cancelled_queues=cancelled)
                return result
            if hasattr(controller, 'frame_pace'):await controller.frame_pace(context)
            else:await asyncio.sleep(.05)
