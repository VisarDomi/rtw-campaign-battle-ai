"""One campaign decision over a real, owner-bound native action catalog."""
import asyncio
import json
import time
import uuid
from typing import Literal
from eb_ai.campaign.city_policies import CityPolicies
from pydantic import BaseModel,Field,StrictInt,StrictBool
from eb_ai.battle.codex_general import CodexGeneral,strict_schema
from eb_ai.transport.codex_transport import request_json
from eb_ai.storage.receipt import atomic_json


# Orders per plan (2026-12-15: a 12-order cap left busy early turns without room for end_turn and cost
# 30-50 s of mid-turn model calls).
MAX_ORDERS=20

class GarrisonMarch(BaseModel):
    city_id:StrictInt
    unit_indices:list[StrictInt]=Field(min_length=1,max_length=20)
    target_x:StrictInt
    target_y:StrictInt
    allow_empty_city:StrictBool


class CharacterMarch(BaseModel):
    character_id:StrictInt
    target_x:StrictInt
    target_y:StrictInt


class OfferedOrder(BaseModel):
    kind:Literal['action']
    action_id:str


class GarrisonOrder(GarrisonMarch):
    kind:Literal['garrison_march']


class CharacterOrder(CharacterMarch):
    kind:Literal['character_march']


ATTACK_GOALS=('decisive_win','kill_general','harass_withdraw','bleed_elites')
STANDING_GOALS=('hold','preserve_army','decisive_win','bleed_elites')


class AttackObjective(BaseModel):
    """What the attacker wants from the battle an attack/besiege order may start (docs/campaign-battles.md)."""
    action_id:str=Field(description='An attack or besiege action of this plan')
    goal:str=Field(description="One of decisive_win, kill_general, harass_withdraw, bleed_elites")
    max_losses_pct:int=Field(ge=0,le=100,description='Losses you accept, percent of the army')
    reason:str=Field(default='',description='One short sentence')


class StandingOrder(BaseModel):
    """How an army or settlement fights if it is attacked before this faction's next turn."""
    target:str=Field(description="'army' or 'settlement'")
    id:int=Field(description='army: the character_id of its commander; settlement: the city id')
    goal:str=Field(description="One of hold, preserve_army, decisive_win, bleed_elites")
    max_losses_pct:int=Field(ge=0,le=100)


MAX_WIRE_ORDERS=30

class CampaignWirePlan(BaseModel):
    intent:str
    note:str
    orders:list[str|OfferedOrder|GarrisonOrder|CharacterOrder]=Field(min_length=1,max_length=MAX_WIRE_ORDERS,
        description='One ordered list of commands, at most 20 incl. marches and end_turn. Commands execute in exactly this order. An offered action may be written as its plain action_id string (e.g. "t25", "end_turn") or as {kind:"action",action_id:...}.')
    battle_objectives:list[AttackObjective]=Field(default_factory=list,max_length=12,
        description='Optional: the objective of each attack/besiege order of this plan if it comes to a battle; default decisive_win')
    standing_orders:list[StandingOrder]=Field(default_factory=list,max_length=40,
        description='Optional: new or changed standing orders for your armies and settlements if they are attacked before your next turn')
    city_policies:CityPolicies|None=Field(default=None,
        description='Optional: set or replace the rules the harness applies to your settlements at the end of every turn, after your orders: a tax rule and construction priorities with a budget. Omit to keep the current ones (city_policies in the report)')

    def resolved(self):
        # An offered action runs at most once; a repeated id is dropped, not a refused plan.
        seen=set();orders=[]
        for order in self.orders:
            if isinstance(order,str) and order.strip():
                order=OfferedOrder(kind='action',action_id=order.strip())
            if isinstance(order,OfferedOrder):
                if order.action_id in seen:continue
                seen.add(order.action_id)
            orders.append(order)
        self.orders=orders
        dropped=[];overflow=[]
        if len(orders)>MAX_ORDERS:
            # Keep end_turn last and the first 19 other commands; ignore extras with visible feedback
            # instead of refusing a whole plan that was only slightly long (DeepSeek none: 21 orders).
            end=[o for o in orders if isinstance(o,OfferedOrder) and o.action_id=='end_turn']
            other=[o for o in orders if not (isinstance(o,OfferedOrder) and o.action_id=='end_turn')]
            keep=other[:MAX_ORDERS-(1 if end else 0)]
            overflow=other[len(keep):]
            for o in overflow:
                label=o.action_id if isinstance(o,OfferedOrder) else (str(o) if isinstance(o,str) else o.kind+' '+str(getattr(o,'city_id',getattr(o,'character_id',''))))
                dropped.append('over the 20-order limit: ignored '+label)
            orders=keep+(end[-1:] if end else [])
            self.orders=orders
        return CampaignPlan(intent=self.intent,note=self.note,
            battle_objectives=[o.model_dump() for o in self.battle_objectives],
            standing_orders=[o.model_dump() for o in self.standing_orders],
            city_policies=self.city_policies.model_dump() if self.city_policies else None,
            actions=[o.action_id for o in self.orders if isinstance(o,OfferedOrder)],
            garrison_marches=[GarrisonMarch(**o.model_dump(exclude={'kind'})) for o in self.orders if isinstance(o,GarrisonOrder)],
            character_marches=[CharacterMarch(**o.model_dump(exclude={'kind'})) for o in self.orders if isinstance(o,CharacterOrder)],
            order_sequence=[({'kind':'action','action_id':o.action_id} if isinstance(o,OfferedOrder) else o.model_dump()) for o in self.orders],
            dropped=dropped)


class CampaignPlan(BaseModel):
    intent:str
    note:str
    actions:list[str]=Field(max_length=MAX_ORDERS,description='Exact offered action IDs in order, after garrison_marches. end_turn, if chosen, must be last.')
    garrison_marches:list[GarrisonMarch]=Field(default_factory=list,max_length=MAX_ORDERS,
        description='Choose any units and one exact offered target per city. These marches execute before actions. At most 20 total orders.')
    character_marches:list[CharacterMarch]=Field(default_factory=list,max_length=MAX_ORDERS,
        description='Choose one destination per offered mobile character, within the map and32 tiles of its observed position. Native pathfinding decides actual progress. Executes after garrison marches, before actions.')
    order_sequence:list[dict]|None=None
    battle_objectives:list[dict]=Field(default_factory=list)
    standing_orders:list[dict]=Field(default_factory=list)
    city_policies:dict|None=None
    dropped:list[str]=Field(default_factory=list)


def _order_error(exc):
    try:parts=['.'.join(str(part) for part in err.get('loc',()))+': '+str(err.get('msg')) for err in exc.errors()[:3]]
    except Exception:parts=[str(exc)]
    return '; '.join(parts)[:240]


def normalize_wire_payload(payload):
    """Tolerate common no-reasoning slips before strict union validation:
    - an orders entry {action_id: value} instead of the action id string;
    - a malformed order object (e.g. the advisor's partial garrison_march dict copied into orders):
      drop that entry with a note (fed back in previous_outcomes) instead of refusing the whole plan."""
    notes=[]
    if isinstance(payload,dict) and isinstance(payload.get('orders'),list):
        orders=[]
        for item in payload['orders']:
            if isinstance(item,dict) and 'kind' not in item and len(item)==1:
                key,value=next(iter(item.items()))
                if key=='action_id' and isinstance(value,str) and value.strip():
                    orders.append(value.strip())
                    notes.append('normalized order '+json.dumps(item,separators=(',',':'))+' to '+value.strip())
                    continue
                if isinstance(key,str) and key.strip():
                    orders.append(key.strip())
                    notes.append('normalized order '+json.dumps(item,separators=(',',':'))+' to '+key.strip())
                    continue
            if isinstance(item,dict):
                kind=item.get('kind')
                try:
                    if kind=='action':OfferedOrder.model_validate(item)
                    elif kind=='garrison_march':GarrisonOrder.model_validate(item)
                    elif kind=='character_march':CharacterOrder.model_validate(item)
                    else:raise ValueError('kind must be action, garrison_march or character_march')
                except Exception as exc:
                    notes.append('orders: ignored invalid order '+json.dumps(item,separators=(',',':'))[:180]+': '+_order_error(exc))
                    continue
            elif not isinstance(item,str):
                notes.append('orders: ignored invalid order '+repr(item)[:180])
                continue
            orders.append(item)
        if len(orders)>MAX_WIRE_ORDERS:
            # Keep end_turn last and trim before Pydantic's MAX_WIRE_ORDERS cap so late-game
            # large-empire plans (e.g. 34 orders) degrade to the first 20 with feedback instead of failing.
            def _is_end(o):return o=='end_turn' or (isinstance(o,dict) and o.get('kind')=='action' and o.get('action_id')=='end_turn')
            end=[o for o in orders if _is_end(o)]
            other=[o for o in orders if not _is_end(o)]
            keep=other[:MAX_ORDERS-(1 if end else 0)]
            for o in other[len(keep):]:
                label=o if isinstance(o,str) else (o.get('action_id') if o.get('kind')=='action' else str(o.get('kind'))+' '+str(o.get('city_id',o.get('character_id',''))))
                notes.append('over the 20-order limit: ignored '+str(label))
            orders=keep+(end[-1:] if end else [])
        payload=dict(payload);payload['orders']=orders
    if isinstance(payload,dict) and payload.get('city_policies') is not None:
        try:CityPolicies.model_validate(payload['city_policies'])
        except Exception as exc:
            payload=dict(payload);payload.pop('city_policies',None)
            notes.append('city_policies: ignored invalid city_policies: '+_order_error(exc)+
                         ' (tax must be keep or highest_keeping_order)')
    return payload,notes


def resolve_wire_actions(wire,back):
    """Map short action ids (plain strings or OfferedOrder) and objective ids back to the native offered
    action ids before resolve()/validation. Compact plain-string actions must be mapped too!
    Also tolerates the model copying an entire offered action line (e.g. 'an19 item A -> B' -> 'an19')
    when its leading token is an exact offered short id."""
    if back is not None:
        def _lookup(raw):
            token=raw.strip()
            if token in back:return back[token]
            if ' ' in token:
                head=token.split(None,1)[0]
                if head in back:return back[head]
            return token
        mapped=[]
        for order in wire.orders:
            if isinstance(order,str):
                short=order.strip()
                if short:order=OfferedOrder(kind='action',action_id=_lookup(short))
            elif isinstance(order,OfferedOrder):
                order.action_id=_lookup(order.action_id)
            mapped.append(order)
        wire.orders=mapped
        for objective in wire.battle_objectives:objective.action_id=_lookup(objective.action_id)
    return wire.resolved()


def static_wire_schema():
    """Cache-stable CampaignWirePlan schema with no per-turn action_id enum.

    Exact offered action_id membership is validated in Python (validate_actions);
    keeping the schema byte-identical across all factions and turns preserves the
    provider prompt cache at token 0 (tools + system prompt). Codex/Claude strict
    output can require every field; the direct-prompt variant below leaves
    optional lists optional so the model omits unchanged/empty fields."""
    return strict_schema(CampaignWirePlan.model_json_schema())


def wire_prompt_schema():
    """Schema for the system prompt: optional battle_objectives/standing_orders/
    city_policies are genuinely optional (omitted when empty/unchanged), cutting
    output tokens on every decision."""
    schema=CampaignWirePlan.model_json_schema()
    def visit(value):
        if isinstance(value,dict):
            value.pop('default',None);value.pop('title',None)
            if value.get('type')=='object':value['additionalProperties']=False
            for item in value.values():visit(item)
        elif isinstance(value,list):
            for item in value:visit(item)
    visit(schema);return schema


def wire_schema(context,actions=None):
    schema=static_wire_schema()
    actions=[a['id'] for a in context['actions']] if actions is None else list(actions)
    if not actions or len(set(actions))!=len(actions):raise ValueError('One unique native action catalog required')
    schema['$defs']['OfferedOrder']['properties']['action_id']['enum']=actions
    return schema


SYSTEM_REFERENCE_KEYS=('faction_description','faction_rulebook','building_effect_reference','unit_type_reference')


def system_reference_block(view):
    """Move the per-faction static reference (and nothing turn-varying) from the user view into
    the system prompt tail. long_term_victory changes with captured settlements and stays in the
    user JSON, so the whole system prefix (rules+schema+static refs) stays cacheable across turns."""
    ref_fields={}
    for rk in SYSTEM_REFERENCE_KEYS:
        if rk in view:ref_fields[rk]=view.pop(rk)
    if not ref_fields:return ''
    return ('\n\nFACTION REFERENCE (static for '+str(view.get('faction_name') or view.get('faction'))+ '):\n'
            +json.dumps(ref_fields,separators=(',',':'),allow_nan=False,ensure_ascii=False))


def battle_prompt_text(campaign_battles:bool)->str:
    """Battle guidance matching the session mode: autoresolve campaign pass vs battlefield battle pass."""
    objectives=('Battles: give each attack or besiege order a battle_objectives entry (goal, max_losses_pct, reason) saying what the battle is for: decisive_win, kill_general (their faction leader or heir leads it), harass_withdraw (bleed them with missiles and fast units, then leave), bleed_elites. '
        "standing_orders say how each army (by its commander's character_id) and settlement fights if attacked before your next turn: hold, preserve_army (withdraw before it is destroyed), decisive_win, bleed_elites, with max_losses_pct; your current ones are in standing_orders of the report, and you only write new or changed ones. ")
    if campaign_battles:
        return ('Battles are fought on the battle map by two battle commanders: attacks on model factions and Eleutheroi are fought instead of autoresolved; other battles stay autoresolved. Your battle objective directs the attacker, and standing orders direct each defender; the attacking commander judged an unreachable objective may withdraw. '+objectives+
            'Commander quality, losses and the objective matter in real battles: fight when the objective is worth the risk and preserve armies you cannot replace. ')
    return ('Battles use ordinary autoresolve in this phase; no battle-map model is called. '+objectives+
        'Battles are autoresolved for now; the objectives and standing orders are recorded and will direct the battle commanders later. ')


class CampaignGeneral(CodexGeneral):
    rulebook=None # Legacy combined rulebook (fallback if rulebook_shared/faction_brief not split).
    rulebook_shared=None # Shared EB 1.2 rules (identical across all 20 factions -> cached in system prompt).
    faction_brief=None # Per-faction rulebook brief (placed in the static prefix of the user prompt).
    prompt_cache=True # Static schema + shared system prompt + static-first per-faction user prefix.
    compact_view=True # The model reads eb_ai.campaign.view's rendering; False sends the raw report (comparisons).

    def __init__(self,**kwargs):
        super().__init__(**kwargs)
        from eb_ai.storage.session_store import schema_file
        self.schema=schema_file(self.directory,static_wire_schema())

    async def choose(self,context):
        if not getattr(self,'_explicit_session_key',False):
            # One shared OpenCode Go conversation per campaign model: every faction request routes to
            # the same backend so the shared Part A prefix stays cached, and repeated faction turns reuse
            # their Part B references too.
            self.session_key='campaign:'+str(self.model)
        call=self.directory/uuid.uuid4().hex;call.mkdir();instructions=call/'instructions.txt'
        full=context.get('mode')=='full-turn'
        from eb_ai.storage.session_store import schema_file,store_for
        # Always use the static cache-stable schema file (for strict CLI schema validation); the direct
        # OpenCode HTTP transport sends the relaxed prompt schema so optional fields may be omitted.
        schema_dict=static_wire_schema()
        if store_for(call/'x.json') is not None:self.schema=schema_file(call,schema_dict)
        else:self.schema=call/'schema.json';atomic_json(self.schema,schema_dict);self.schema.chmod(0o444)
        self.prompt_schema=wire_prompt_schema()
        shared_rules=self.rulebook_shared if self.rulebook_shared is not None else self.rulebook
        def _prepare():
            report_input=dict(context)
            if full and self.faction_brief and 'faction_rulebook' not in report_input:
                report_input['faction_rulebook']=self.faction_brief
            if self.compact_view and full:
                from eb_ai.campaign.view import model_view,FORMAT
                view,back=model_view(report_input)
            else:view,back,FORMAT=report_input,None,''
            # Move static per-faction reference into the system prompt (Part B, after Part A shared rules):
            # Anthropic places its cache breakpoint at the end of system, so Part A+B (~20k tokens) hits
            # cache across turns of the same faction while dynamic user JSON shrinks in half; automatic-prefix
            # providers (DeepSeek/OpenAI) still hit Part A across all 20 factions AND Part A+B per faction.
            faction_ref_block=system_reference_block(view) if full and self.compact_view and isinstance(view,dict) else ''
            instructions.write_text('You control only the stated NPC faction in Europa Barbarorum. Return CampaignPlan JSON only. '
            'No tools, files, commands, coding, images or invented actions. Return one orders list with 1..20 commands total. '
            'Use kind=action with action_id copied exactly from an offered actions line (short ids like b3, r5, t2, h1, x1, or the literal end_turn); never invent an id, placeholder or copy an old id from previous_outcomes. In the orders list you may write an action as just its id string (e.g. "t25" or "end_turn") or as {"kind":"action","action_id":"t25"}. '
            'Use kind=garrison_march only for a city in garrison_march_catalog; use kind=character_march only for a character in character_march_catalog. They execute in exactly the listed order. At most 20 orders total including end_turn. '
            'All costs are real native quotes; stay within the stated treasury. Only issue orders for your stated faction. '
            'Demolition permanently removes a building and its benefits: use it only for a deliberate strategic reason, never as routine income. Do not spend a quoted refund before its removal is verified and the treasury is observed again. At most one demolition per settlement per plan: a removal changes that settlement\'s other quotes. '
            'The human faction\'s own orders and turn belong to the player; you may fight that faction through legal attacks. '
            +('Act as this faction\'s ruler for its whole turn. Balance its economy, recruitment, repairs and retraining, '
            'army and agent movement, defence, attacks and sieges. Keep a sensible reserve rather than spending all money. '
            'Use economy_history when supplied: the treasury alone is not a sustainable spending budget. '
            'Precomputed tools are supplied in the report: military_summary (field/garrison totals, active_sieges), armies[].unit_count/men/base_upkeep, cities[].garrison_men/garrison_base_upkeep, and computed advisor findings. Rely on those numbers instead of summing unit lines, counting troops or scanning siege equipment yourself; spend your reasoning on strategy, risk and objectives. '
            'If the observed between-turn cash change is negative, protect reserves and prioritize an affordable recovery. '
            'When legal tax changes are offered, balance sustainable revenue against public order and growth. '
            'Choose at most one tax level per settlement in one plan; do not change taxes back and forth. '
            'If plan_validation_feedback is present, correct that refusal before submitting a new plan. '
            'That history includes external events and scripts; it is not a guaranteed forecast or a pure upkeep figure. '
            'Use the full owned city/garrison, unit and agent observations and the supplied base unit references. '
            'Use building_effect_reference when supplied to compare the economic, growth, order and military effects of current and offered building levels. '
            'These are conditional base definitions, not marginal-income forecasts; native eligibility, prices and city projections take priority. '
            'A character move brings its leading army when leading_units>0. An attached or garrison general with leading_units=0 brings only his bodyguard. '
            'Use garrison_march orders to mobilize troops: city_id is the catalog city_id; unit_indices MUST be a non-empty subset of that same city\'s movable_unit_indices only (never use a garrison index outside that list); target_x/target_y MUST copy one exact [x,y] pair from that same city\'s targets list (the settlement\'s own tile is never a target). '
            'You choose the army composition from those movable indices only. Leave a sensible defence and consider public order, unless a deliberate evacuation is better. '
            'Taking every unit of the city (len(unit_indices)==unit_count) REQUIRES allow_empty_city=true. Use at most one garrison march per city and at most 20 orders total in the single orders list. '
            'You may return only marches, then inspect the resulting armies in your next decision. '
            'Use character_march orders for efficient longer travel, reconnaissance and army concentration: choose a map coordinate within32 tiles of an offered character. '
            'These destinations are intentions, not promises of legal terrain or arrival. Native pathfinding and movement points apply, and occupied destinations require contextual actions. '
            'A partial journey can continue in a later decision from its newly observed position. Prefer purposeful travel toward known cities and objectives over single-tile wandering. '
            'A character with route_points>0 or queued_route_segments>0 already has a native route, possibly a pending agent mission. Normally let it continue; a fresh movement order deliberately replaces that route. '
            'A stored future route is an intention, not proof of automatic progress under model control. If an approach is still stationary next turn with renewed movement, choose a fresh offered continuation or march as needed. Never resend an instruction whose effect is unknown. '
            'A merge with action_pending=true is not a combined army. Reassess the actual current rosters before attacking or relying on its combined strength. '
            'A mission with mission_pending=true has no observed outcome yet. Never count it as a success or issue it again just because travel takes another season. '
            'Use fog_of_war and visible_contacts for current knowledge: an unknown owner or enemy strength is unknown, not zero or neutral. '
            'since_your_last_turn summarizes what changed for your faction since your previous turn (losses, gains, new sieges, nearby new enemy armies): react to it. '
            'Read advisor first: computed findings from your own observation, most urgent first, each with the offered action ids that address it. calendar gives the season: plan offensives for spring and summer. '
            'Each turn has three duties in this order: fix the urgent findings; put armies to work (in spring, summer and autumn at least one field army should march toward or attack a target from nearest_targets unless every army is needed to defend); then spend the rest on buildings and recruits. '
            'A field army listed as available in advisor comes with a ready garrison_march (city_id, target_x, target_y): add the unit_indices to take, keeping the cheapest units at home. Buildings alone never win: expansion needs armies that move and fight. '
            'Put the whole turn in one plan when its orders do not need an earlier result observed; use a second decision only when an attack, siege, merge, march, battle or agent mission must be observed first or the 20-order limit leaves no room for end_turn. '
            'Everything a city can order now is in actions; build_not_available_now and recruit_not_available_now list what it cannot order yet (requirements not met or not affordable), with costs for planning savings. '
            'A build action may carry adds_units: the units that construction would let this city recruit that it cannot recruit now (EB ties units to the region). Use it to plan barracks and stables toward the medium and expensive army setups. '
            'A heir action makes that family member the faction heir through the family tree (the engine otherwise picks by influence). Prefer a young general who is vigorous, then sharp, then charismatic; all three superior (scv) is best. '
            'Only change heir when you have no heir or the advisor names a strictly better candidate (or set auto_heir:true in city_policies); do not cycle heirs between turns. '
            'Do not ping-pong ancillaries back and forth between the same generals; consolidate them on your leader, heir, or main front commander. '
            'Each own character shows rating (sharp, charismatic, vigorous: inferior, average or superior), scv when all three are superior, age_estimate, faction_leader, faction_heir, condition (tired, wearied, exhausted, rested, poorly supplied, forced marching) and movement_percent_left: lead field armies with vigorous, rested generals and let exhausted ones rest a turn in friendly land. '
            'nearest_targets lists settlements you do not own, nearest first with rebel and victory settlements ahead, each with its owner as you last saw it and your nearest army; '
            'nearest_army.march_toward is a charted land tile within reach for a character_march toward that target. Pick targets there and move armies toward them over several turns. '
            'Known settlements not visible now may carry last_seen_owner and last_seen_turn from your own earlier observation; ownership may have changed since. '
            'Explored settlements can have an unknown current owner. Do not assume unseen enemies remain where they were. '
            'Fort/watchtower, naval, diplomacy and agent mission orders may only be used when exact legal actions are offered. '
            'Open diplomacy only when you want a specific treaty (ceasefire, missing trade rights, alliance, or buying a settlement); skip diplomacy if trade rights are already active and you have nothing to propose. '
            'Plan spying before laying a siege when useful: spy entry into an already besieged city is currently unadmitted by this harness. '
            'Use long_term_victory, when supplied, as your eventual faction objective: maximize the chance of fulfilling it in the far future. '
            'Plan across many future turns. Build a sustainable economy and military position for eventual victory. '
            'Use quiet turns for reconnaissance, army concentration and preparation toward those objectives; a lack of visible enemies does not make permanent inactivity a strategy. '
            +MILITARY_GUIDANCE+
            'When disbanding is offered, consider surplus upkeep during persistent deficits while protecting the forces and garrisons you need. '
            'Stopping new purchases does not cure a recurring upkeep/wage deficit. Use structured base_costs and offered base_upkeep hints to compare nonessential forces, while treating native settlement costs and observed cash changes as authoritative. Base costs are not exact current charges or guaranteed disband savings. '
            'The objective is grounded in the mod leader trait and active victory script. Unobserved leader traits or victory progress remain unknown. '
            'Choose up to 20 useful offered orders in one plan, including end_turn when nothing needs observing first. '
            'Ancillary transfers: a listed transfer is already in position (never order a join just to transfer an ancillary); each ancillary can be given only once per plan, each receiver holds at most 8, and duplicate or excluded ancillaries are refused. Send only the specific transfers you want, not bulk copies of the same item to many receivers. '
            'A join merges two friendly armies; their combined unit count must be 20 or less, and the join must be offered. '
            'After execution you will receive fresh state and exact outcomes, including refused commands. '
            'Do not repeat a refused action without a relevant change. Do not march units back and forth. '
            'Use army composition, numbers, position and movement points when selecting fights. '
            +battle_prompt_text(bool(getattr(self,'campaign_battles',False)))+
            'city_policies run your settlements for you at the end of every turn after your own orders, so with many settlements set them once and spend your orders on armies and diplomacy: '
            'tax highest_keeping_order with min_public_order (e.g. 100), build_priorities with build_budget_per_turn and keep_reserve, exclude_city_ids, plus optional auto_repair, auto_upgrade_core and auto_heir. '
            'tax highest_keeping_order sets each settlement to the highest tax whose forecast public order stays at min_public_order or above; '
            'build_priorities (building types, most wanted first) fill every empty construction queue with the first one offered and affordable, within build_budget_per_turn and above keep_reserve. '
            'Settlements you order yourself that turn, and exclude_city_ids, are left alone. What the policies did appears in previous_outcomes. '
            'When the turn is complete choose end_turn as your last action. A plan without end_turn means you are asked again after its orders run, which delays the whole round and costs another model call: include end_turn in every plan whose orders are only tax, build, recruit, retrain, repair, disband, ancillary, heir, demolition or city_policies; leave end_turn out only when an attack, siege, merge, march, battle or agent mission must be observed before ordering more. Diplomacy and agent missions may only be used when offered. '
            'Write compact minified JSON: intent one short sentence, note at most 30 words of durable strategy, and omit battle_objectives, standing_orders and city_policies when empty or unchanged. '
            'Any ignored invalid sub-order is reported back in previous_outcomes; never repeat it. Note that not every action in the menu is referenced by the schema: orders[].action_id must exactly match an offered short id. '
            'Your note persists for this faction; record the strategy and what the next turn should do.' if full else
            'This first controlled integration case exposes one city and construction only: choose exactly one '
            'enabled construction that is sensible for an economic foundation, then end_turn. '
            'Recruitment, movement and diplomacy are not exposed in this case. This is a harness proof, not a model ranking.')
            +('\n\n'+shared_rules if full and shared_rules else '')+FORMAT
            +('\n\nREASONING DISCIPLINE: keep internal reasoning brief and decisive (target under 1,000 words). '
              'Scan urgent advisor items, threats and military opportunities, pick the highest-impact orders, '
              'and output the JSON immediately instead of auditing every minor settlement or upkeep split.' if full else '')
            +faction_ref_block)
            pretty=json.dumps(context,separators=(',',':'),allow_nan=False)
            (call/'campaign-report.json').write_text(pretty+'\n')
            prompt_str=json.dumps(view,separators=(',',':'),allow_nan=False,ensure_ascii=False)
            if back is not None:(call/'model-view.json').write_text(prompt_str+'\n')
            rec={'model':self.model,'effort':self.effort,'phase':'requesting','faction':context['faction'],'turn':context['turn'],
                 'prompt_bytes':len(prompt_str.encode()),'formatted_report_bytes':len(pretty.encode())}
            atomic_json(call/'receipt.json',rec)
            return prompt_str,rec,back
        prompt,receipt,back=await asyncio.to_thread(_prepare)
        began=time.monotonic();usage=None;text=None
        try:
            text,usage=await request_json(self,call,instructions,prompt)
            payload,normalized=normalize_wire_payload(json.loads(text))
            if normalized:receipt['normalized_orders']=normalized
            wire=CampaignWirePlan.model_validate(payload)
            receipt.update(model=getattr(self,'last_model',self.model),effort=getattr(self,'last_effort',self.effort))
            if getattr(self,'last_failover',None):receipt['failover']=self.last_failover
            result=resolve_wire_actions(wire,back)
            if normalized:result.dropped=[*normalized,*result.dropped]
            offered={a['id']:a for a in context['actions']}
            if full:
                over_treasury=fit_to_treasury(result,context)
                if over_treasury:receipt['dropped_over_treasury']=over_treasury;result.dropped=[*result.dropped,*over_treasury]
                if over_treasury and not result.actions and not result.garrison_marches and not result.character_marches:
                    raise ValueError('Campaign plan exceeds the real treasury')
                validate_actions(result,context)
            elif result.garrison_marches or result.character_marches or len(result.actions)!=2 or result.actions[-1]!='end_turn' or result.actions[0] not in offered or result.actions[0]=='end_turn':
                raise ValueError('Controlled campaign proof needs one offered construction followed by end_turn')
            receipt.update(phase='validated',seconds=time.monotonic()-began,actions=result.actions,
                           garrison_marches=[m.model_dump() for m in result.garrison_marches],
                           character_marches=[m.model_dump() for m in result.character_marches],orders=result.order_sequence,usage=usage)
            atomic_json(call/'receipt.json',receipt);return result
        except BaseException as error:
            receipt.update(phase='cancelled' if isinstance(error,asyncio.CancelledError) else 'failed',
                seconds=time.monotonic()-began,error=type(error).__name__+': '+str(error))
            if usage is not None:receipt['usage']=usage
            if text is not None:receipt['raw_answer']=str(text)[:4000]
            if getattr(error,'rate_limit_retries',None) is not None:receipt['rate_limit_retries']=error.rate_limit_retries
            if getattr(error,'rate_limit_retry_records',None):receipt['rate_limit_retry_records']=error.rate_limit_retry_records
            if getattr(error,'status_code',None):receipt['http_status']=error.status_code
            if getattr(error,'http_response',None):receipt['rate_limit_response']=error.http_response
            atomic_json(call/'receipt.json',receipt)
            await self.close();raise
        finally:
            if self.proc is not None and self.proc.returncode is not None:self.proc=None


# Haiku treated unknown enemy strength as a standing veto and chose none of
# 70 offered attacks in six seasons; expansion and victory need fighting.
MILITARY_GUIDANCE=('Unknown enemy strength is uncertainty to weigh, not a reason for indefinite delay. Reduce it with an offered spy mission when one is practical; '
    'otherwise judge an offered attack from your own committed force size, quality and position, the target and what success would gain. '
    'A completed spy mission against an army does not add lasting strength details to these observations, so spying the same army again reveals nothing new; '
    'when its strength stays unknown, decide from your own force rather than waiting for intelligence that will not arrive. '
    'Taking settlements is normally required for expansion and for your victory conditions; a faction that never fights cannot win. '
    'Avoid reckless attacks that would leave your own cities exposed. '
    'Attack on a settlement assaults as soon as the engine allows; use it only with a force able to win the assault. '
    'Each visible settlement shows its walls (none, wooden_pallisade, wooden_wall, stone_wall, ...). Walls of any kind '
    'fall only to siege equipment (ram, ladders, siege tower, sapping point) worked by infantry. An army that besieges a '
    'settlement is offered to build equipment: each item costs build points, the army makes its build points every turn '
    '(armies[].siege shows them, the queue and what is built). A walled settlement can be assaulted only by the army '
    'that besieges it once equipment is built; build enough for the walls before you assault, and an unwalled one '
    '(walls none) can be attacked directly. Do not count on elephants at gates. '
    'Besiege lays a siege without assaulting: against a walled settlement the army stays in place while the defenders\' supplies run down over several turns, and the town may surrender. '
    'An unwalled settlement, a sally or a relieving army can still bring a battle, so besiege with a force able to hold its position. ')


DEMOLITION_PER_CITY=('Choose at most one demolition per settlement in a plan: a removal changes that settlement\'s remaining '
    'building quotes, so observe it again before another demolition there')


def fit_to_treasury(plan,context):
    """Drop the costliest paid orders until the plan fits the real treasury; returns what was dropped.
    An over-budget plan used to be refused and asked again (2026-12-15: 43 s lost, then a 48 s retry)."""
    offered={a['id']:a for a in context.get('actions',[])};dropped=[]
    while sum(offered.get(k,{}).get('cost',0) or 0 for k in plan.actions)>max(0,context.get('money',0)):
        paid=[k for k in plan.actions if (offered.get(k,{}).get('cost') or 0)>0]
        if not paid:break
        costly=max(paid,key=lambda k:offered[k]['cost'])
        plan.actions.remove(costly);dropped.append('over the treasury: '+str(offered[costly].get('description')))
        if getattr(plan,'order_sequence',None):plan.order_sequence=[o for o in plan.order_sequence if o.get('action_id')!=costly]
    return dropped


def validate_actions(plan,context):
    offered={a['id']:a for a in context['actions']}
    marches=getattr(plan,'garrison_marches',[])
    travel=getattr(plan,'character_marches',[])
    dropped=getattr(plan,'dropped',None)
    if dropped is None:dropped=[]
    if not 1<=len(plan.actions)+len(marches)+len(travel)<=MAX_ORDERS:raise ValueError('A campaign plan needs 1..20 total orders')
    if len(set(plan.actions))!=len(plan.actions):raise ValueError('Duplicate actions in one campaign plan')
    # A hallucinated/stale action id is dropped with feedback, like a bad travel or objective; refusing the
    # whole plan wasted a full model call on one wrong id (DeepSeek none: 10 validation failures in 2 rounds).
    actions=[]
    for key in plan.actions:
        if key not in offered:
            dropped.append('actions: '+str(key)+' is not one of the offered action_ids; ignored')
        else:actions.append(key)
    plan.actions=actions
    if 'end_turn' in plan.actions and plan.actions[-1]!='end_turn':raise ValueError('end_turn must be last')
    sequence=getattr(plan,'order_sequence',None)
    if sequence and any(o['kind']=='action' and o['action_id']=='end_turn' for o in sequence[:-1]):raise ValueError('end_turn must be last across all orders')
    # One heir, one tax level, one demolition, one temple build per settlement, and one diplomacy talk per target faction: later duplicates are dropped with feedback.
    # Also simulate per-settlement recruitment population floor (>=400) and native queue limits (recruit<=9, build<=6) across same-plan orders.
    filtered=[];heir_seen=False;tax_cities=set();demolition_cities=set();temple_cities=set();diplo_factions=set()
    city_pop={};city_rec_q={};city_bld_q={}
    for c in context.get('cities',[]) or []:
        cname=c.get('name') if isinstance(c,dict) else None
        if not cname:continue
        pop=c.get('population') if isinstance(c.get('population'),int) else (c.get('economy') or {}).get('population')
        if isinstance(pop,int):city_pop[cname]=pop
        queues=c.get('queues') if isinstance(c.get('queues'),dict) else {}
        rq=c.get('recruit_queue') if isinstance(c.get('recruit_queue'),int) else (len(queues['recruitment']) if isinstance(queues.get('recruitment'),list) else None)
        if isinstance(rq,int):city_rec_q[cname]=rq
        bq=c.get('build_queue') if isinstance(c.get('build_queue'),int) else (len(queues['construction']) if isinstance(queues.get('construction'),list) else None)
        if isinstance(bq,int):city_bld_q[cname]=bq
    for key in plan.actions:
        action=offered[key]
        if key.startswith('heir-'):
            if heir_seen:
                dropped.append('actions: extra heir choice '+str(key)+' ignored (choose at most one heir per plan)')
                continue
            heir_seen=True
        if action.get('policy')=='tax':
            city=action['city_id']
            if city in tax_cities:
                dropped.append('actions: extra tax change '+str(key)+' for city_id '+str(city)+' ignored (choose at most one tax level per settlement)')
                continue
            tax_cities.add(city)
        if key.startswith('demolish-'):
            city=action.get('city')
            if city in demolition_cities:
                dropped.append('actions: extra demolition '+str(key)+' for '+str(city)+' ignored ('+DEMOLITION_PER_CITY+')')
                continue
            demolition_cities.add(city)
        if key.startswith(('build-','repair-')):
            city=action.get('city')
            if key.startswith('build-'):
                desc=str(action.get('description') or '')
                btype=desc.split()[1] if desc.startswith('build ') and len(desc.split())>=2 else ''
                if btype.startswith('temple_') and city:
                    if city in temple_cities:
                        dropped.append('actions: extra temple '+str(key)+' ('+btype+') in '+str(city)+' ignored (a settlement can build at most one temple chain)')
                        continue
                    temple_cities.add(city)
            if city in city_bld_q:
                if city_bld_q[city]>=6:
                    dropped.append('actions: '+str(key)+' in '+str(city)+' ignored (construction queue full 6/6)')
                    continue
                city_bld_q[city]+=1
        if key.startswith(('recruit-','retrain-')):
            city=action.get('city');men=action.get('soldiers') or 0
            if city in city_rec_q and city_rec_q[city]>=9:
                dropped.append('actions: '+str(key)+' in '+str(city)+' ignored (recruitment queue full 9/9)')
                continue
            if city in city_pop and isinstance(men,int) and men>0 and city_pop[city]-men<400:
                dropped.append('actions: '+str(key)+' in '+str(city)+' ignored (remaining population '+str(city_pop[city])+' cannot spare '+str(men)+' men above the 400 floor)')
                continue
            if city in city_pop and isinstance(men,int) and men>0:city_pop[city]-=men
            if city in city_rec_q:city_rec_q[city]+=1
        if key.startswith('diplomacy-'):
            tfid=action.get('target_faction')
            if tfid is not None and tfid in diplo_factions:
                dropped.append('actions: extra diplomacy '+str(key)+' with faction '+str(tfid)+' ignored (at most one talk per faction per turn)')
                continue
            if tfid is not None:diplo_factions.add(tfid)
        filtered.append(key)
    plan.actions=filtered
    if sequence:
        kept_ids=set(filtered)
        plan.order_sequence=[o for o in sequence if o.get('kind')!='action' or o.get('action_id') in kept_ids]
    cost=sum(offered[action].get('cost',0) for action in plan.actions)
    if cost>max(0,context['money']):raise ValueError('Campaign plan exceeds the real treasury')
    catalog={c['city_id']:c for c in context.get('garrison_march_catalog',[])};seen=set();kept_marches=[]
    for march in marches:
        city=catalog.get(march.city_id);reason=None;indices=march.unit_indices
        if city is None or march.city_id in seen:reason='needs one offered city, at most once per plan'
        elif len(set(indices))!=len(indices) or any(i not in city['movable_unit_indices'] for i in indices):
            reason='unit_indices must be a unique subset of city '+str(march.city_id)+"'s movable_unit_indices "+str(city['movable_unit_indices'])+' (got '+str(indices)+')'
        elif {'x':march.target_x,'y':march.target_y} not in city['targets']:
            reason='destination ('+str(march.target_x)+','+str(march.target_y)+') was not offered for city_id '+str(march.city_id)+'; choose one of its listed targets: '+', '.join('('+str(t['x'])+','+str(t['y'])+')' for t in city['targets'][:10])+('...' if len(city['targets'])>10 else '')
        elif len(indices)==city['unit_count'] and not march.allow_empty_city:
            reason='Emptying a city needs explicit allow_empty_city=true when every garrison unit is selected'
        if reason:
            dropped.append('garrison_march city_id '+str(march.city_id)+' ignored: '+reason)
            continue
        seen.add(march.city_id);kept_marches.append(march)
    if len(kept_marches)!=len(marches) or any(m not in kept_marches for m in getattr(plan,'garrison_marches',[])):
        if hasattr(plan,'garrison_marches'):plan.garrison_marches=kept_marches
    catalog={c['character_id']:c for c in context.get('character_march_catalog',[])};seen=set()
    bounds=context.get('character_march_bounds',{})
    # A travel order that cannot run is dropped with feedback, like a wrong battle objective: refusing
    # the whole plan cost a full second model call (2026-12-15: 3 of 4 validation failures were travel).
    kept_travel=[]
    for march in travel:
        actor=catalog.get(march.character_id);reason=None
        if actor is None or march.character_id in seen:reason='needs one offered mobile character, at most once per plan'
        elif not 0<=march.target_x<bounds.get('width',0) or not 0<=march.target_y<bounds.get('height',0):reason='destination is outside the map'
        elif not 1<=max(abs(march.target_x-actor['x']),abs(march.target_y-actor['y']))<=32:reason='destination must be 1..32 tiles from the observed character'
        elif [march.target_x,march.target_y] in actor.get('refused_targets_from_here',[]):
            reason='the game already refused this march from this same tile: no land path (another landmass or blocked); choose another target, or carry the army by sea'
        if reason:
            dropped.append('character_marches: travel of character '+str(march.character_id)+' to ('+str(march.target_x)+','+str(march.target_y)+') ignored: '+reason)
            continue
        seen.add(march.character_id);kept_travel.append(march)
    if len(kept_travel)!=len(travel):
        if hasattr(plan,'character_marches'):plan.character_marches=kept_travel
    if sequence:
        from collections import Counter
        allowed_actions=Counter(plan.actions)
        allowed_garrison=Counter((m.city_id,tuple(m.unit_indices),m.target_x,m.target_y,bool(m.allow_empty_city)) for m in kept_marches)
        allowed_travel=Counter((m.character_id,m.target_x,m.target_y) for m in kept_travel)
        filtered=[]
        for o in sequence:
            kind=o.get('kind')
            if kind=='action':
                key=o.get('action_id')
                if allowed_actions[key]<=0:continue
                allowed_actions[key]-=1
            elif kind=='garrison_march':
                key=(o.get('city_id'),tuple(o.get('unit_indices') or []),o.get('target_x'),o.get('target_y'),bool(o.get('allow_empty_city')))
                if allowed_garrison[key]<=0:continue
                allowed_garrison[key]-=1
            elif kind=='character_march':
                key=(o.get('character_id'),o.get('target_x'),o.get('target_y'))
                if allowed_travel[key]<=0:continue
                allowed_travel[key]-=1
            filtered.append(o)
        plan.order_sequence=filtered
    if not plan.actions and not kept_marches and not kept_travel:
        raise ValueError('Every order of this plan was ignored: '+'; '.join(dropped[-8:]))
    # Optional battle fields: a wrong entry is dropped with feedback; it never refuses the plan's orders.
    attacks={key for key in plan.actions if key.split('-',1)[0] in ('attack','besiege')}
    kept=[]
    for objective in getattr(plan,'battle_objectives',[]) or []:
        key=objective['action_id']
        if key not in attacks or any(o['action_id']==key for o in kept):
            dropped.append('battle_objectives: '+str(key)+' is not an attack or besiege order of this plan (or has two objectives); ignored')
        elif objective.get('goal') not in ATTACK_GOALS:
            dropped.append('battle_objectives: '+str(key)+' goal '+str(objective.get('goal'))+' is not one of '+', '.join(ATTACK_GOALS)+'; ignored (defaults to decisive_win)')
        else:kept.append(objective)
    if hasattr(plan,'battle_objectives'):plan.battle_objectives=kept
    characters={c.get('id') for c in context.get('characters',[]) if isinstance(c,dict)}
    cities={c.get('id') for c in context.get('cities',[]) if isinstance(c,dict)}
    orders=[]
    for order in getattr(plan,'standing_orders',[]) or []:
        target=order.get('target')
        if target in ('city','cities','settlement'):order['target']=target='settlement'
        elif target in ('army','character','commander','general'):order['target']=target='army'
        else:
            dropped.append('standing_orders: target '+str(target)+' must be army or settlement; ignored');continue
        if order['id'] not in (characters if target=='army' else cities):
            dropped.append('standing_orders: '+target+' '+str(order['id'])+' is not one of yours (army = commander character_id, settlement = city id); ignored')
        elif order.get('goal') not in STANDING_GOALS:
            dropped.append('standing_orders: '+target+' '+str(order['id'])+' goal '+str(order.get('goal'))+' is not one of '+', '.join(STANDING_GOALS)+'; ignored')
        else:orders.append(order)
    if hasattr(plan,'standing_orders'):plan.standing_orders=orders
    if hasattr(plan,'dropped'):plan.dropped=dropped
