# Diplomacy, agents and generals: how they work

The user's decisions (2026-12-15) are in docs/player-doctrine.md; the evidence for each
claim below is the named private run (runtime/battle-ai/sessions, records in each run's
SQLite stores). Code: `battle-ai/eb_ai/campaign_diplomacy.py` (model talks),
`campaign_human_diplomacy.py` (the human seat), bridge actions `diplomacy_state`,
`diplomacy_click_term`, `diplomacy_set_amount`, `submit_diplomacy_model_reply`,
`probe_offer_diplomacy`, `human_diplomacy_requests`, `register_human_diplomacy_answer`.

## A talk between two model factions

1. **Opening.** A diplomat within 8 tiles of another faction's settlement makes the
   catalog offer "Open talks with X using Y (state)". The order walks the envoy there
   (finishing the journey in its own turn, before end_turn) and opens the stock scroll.
2. **Offer.** The proposer's model picks one option and writes a message. Options are the
   rows the engine's scroll lists (no influence threshold, the user's rule), the
   combinations ceasefire + trade rights, alliance + trade rights and exchange maps, and
   amount terms: payments either way (1,000-10,000, only what the proposer can pay),
   tribute (250 or 500 a turn for 10 turns), a ceasefire with a payment either way, and
   buying one of the other side's visible settlements for 5,000-20,000.
3. **Answer.** The other faction's model reads the offer from its own side ("They give
   us...", "We pay them..."), the message, the envoy's influence and its own leader's,
   and accepts, rejects, or counters once.
4. **Counter.** The proposer's model accepts or rejects the counter. Done, all in the
   proposer's turn: nothing waits for another turn, so a reboot never leaves a talk
   half-way.
5. **Apply.** The final terms are clicked into the stock proposal (amounts through the
   proposal's own setters, below), the proposal is sent, and the bridge injects the
   answer at the stock policy call (0x5BA2A3), bound to the exact proposal hash. The
   engine applies what is agreed. Ceasefire, alliance and trade rights are checked against
   the native relation afterwards, a bought settlement against the proposer's own
   settlements; the rest are recorded (`formal_effects`).
6. **Memory.** Both factions' diplomatic histories keep the talk (offer, message, reply).
   The dashboard lists the latest talks in the models' own words.

What the engine allows (read live): native term rows 0 alliance, 1 ceasefire, 2 military
access, 3 trade rights, 4 attack faction, 5 give region, 6 single payment, 7 tribute,
8 "Accept or we will attack", 9 map information, 10 bribe, 11 protectorate, 12 "Name your
price to our reasonable demands". A proposal that only asks gets row 12 from the engine
itself, then row 8 is offered. A protectorate is offered only at war (for the losing side),
military access only between allies, an alliance only where relations allow; right after a
ceasefire the scroll has trade rights, map information, bribe and the amount terms only.

Amount terms: the scroll's amount choice (0xBEBD18) calls the proposal's stock setters
(proposal at scroll root +0x318): single payment 0x5AEF30 / 0x5AEF48 (+0x30 / +0x34),
tribute 0x5AEEBC / 0x5AEEF4 (amount +0x38 / +0x3C, turns +0x40 / +0x44), region
0x5AEF60 / 0x5AF0E4 (bitsets of 200 regions from +0x54 / +0x74; the setters check that
the giver owns it). `diplomacy_set_amount` calls the same setters and the scroll's refresh.

A proposal to a model faction that has already played in the round: the receiver keeps
its manual controller, which has no AI diplomacy manager, so the bridge gives it the stock
AI controller for that one answer call (0x5B6112) and restores the manual controller and
its manual city policies right after.

## With the human seat: one turn delayed

The engine asks the receiver for its answer inside the proposal call, where no model can
answer, so with the human it takes turns (the user's design):

1. **The human only offers**, in the game's own scroll. A first offer of some terms is a
   request: the other side answers natively "We will weigh these terms and give our
   answer next season. Ask again then." Nothing is applied.
2. **The faction's model decides in its own turn**: accept, reject or a counter-offer, with
   a message; the answer is registered in the bridge.
3. **Next turn the same offer** gets that answer natively (accepted terms applied), with
   the model's message as the reply in the scroll. A counter is named in the reply;
   offering exactly those terms concludes at once.
4. **A model may approach the human**: its envoy opens talks, its model picks terms and a
   message, and the offer is registered the same way; the human concludes it by offering
   those terms within two turns, or ignores it. The message is on the dashboard.

Answers are keyed by the selected native rows and the proposal's amounts (type, side,
amount or region), stay open for two of the human's turns, and are re-registered from the
diplomatic records after a restart. In private all-model runs the original human seat is
played by its model through exactly this path.

## Evidence

- Ceasefire, model to model, words by both models: cheap-diplotalk-2r-v10.
- Map exchange (forced): cheap-diplomaps-2r-v2.
- Protectorate demand, counter and final rejection, relation unchanged: cheap-diploprot-2r-v1.
- Human seat, ceasefire request then concluded, map exchange answered: cheap-humandiplo-4r-v3.
- Payment: Ptolemaioi offered the human seat a ceasefire and 1,000, concluded in turn 3,
  treasury 16,401 -> 17,401: cheap-humanamounts-4r-v4.
- Settlement purchases and payment offers, all refused or countered ("We will not give up
  Chalkis... We will consider 10000 in payment without any transfer of territory"; the
  human seat's stand-in asked for Tarsos: "Tarsos is not for sale"): cheap-diploamounts-5r-v3.
- Natural use, no forced orders: cheap-natural-10r-v1 (+ continuation) and
  cheap-natural-10r-v2. Koinon Hellenon, losing a war with Makedonia, offered to buy
  Korinthos back, a ceasefire, and a ceasefire with a payment; Makedonia refused or
  countered each; one ceasefire was agreed. A talk costs ~17 s (two or three model calls).
- Long natural campaign (cheap-natural-20r-v1 and its extensions, turns 0-60, all passed
  after the fixes in the harness issues): talks every few turns; trade rights agreed by a
  counter, a map exchange agreed, purchases refused ("Tarsos stays with us. 10,000 does not
  cover giving up a city on our border"); Ptolemaioi offered to buy Antiocheia from the
  human seat for 5,000 and later to sell it Sidon for 10,000 (registered offers).
- Not yet agreed in any run: alliance and military access (the engine had not offered them
  between the pairs that talked).
- Bugs found and fixed on the way are in docs/campaign-harness-issues.md (the crash on a
  played receiver, travel finishing at end turn, the term mask, the 127-character request
  reader, the region bitset, the engine's demand rows).

## Agents

- Wages: the advisor lists each faction's agents (spy 100, assassin 200, diplomat 50 base
  wage from descr_character.txt), the idle ones, and warns when there are more than
  useful (2 diplomats, 1 assassin, max(2, settlements / 3) spies).
- Spies scout (the user's rule, in the rulebook); a spy that opens the gates is no reason
  to assault without enough siege equipment.
- A spy standing near an enemy army discloses nothing in the stored native intelligence:
  across 22,005 saved faction-turn reports, 163 enemy armies stood within one tile of a
  viewer's spy, all at disclosure level -1; only a spy mission raised it (to 3).
- Assassin targets: a general's command and influence show in the assassination offer
  only after the faction's spying disclosed his army (bodyguard at disclosure level 3),
  e.g. "Attempt to assassinate X (spied: command 3, influence 2)" (bridge peek-v75). Not yet
  seen with a disclosed target in a run.
- Watchtowers are recommended for large empires; forts are not offered.

## Generals

Rules we have (doctrine and rulebook): vigorous, then sharp, then charismatic for the
leader, the heir and every army commander; the heir young, commanding an army, about 30
years younger, nobody with more stars than the heir; the leader and heir on the two main
fronts with a chirurgeon; languorous men govern the core; watch ages and boredom in towns.

Ancillary transfer (the user's description: both generals in one stack, drag onto the other
general's icon; at most 8, no clashes): built on the stock transfer behind that drag
(0x5A6E44), offered as "Give X from A to B", verified in cheap-ancxfer-1r-v2.

**No rules yet** (waiting on the user): which traits to cultivate or avoid by what a
general does, which ancillaries matter beyond the healer, who governs which settlement.
