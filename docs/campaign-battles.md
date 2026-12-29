# Campaign battles fought by the battle AI (design)

Today every battle in a model campaign is autoresolved. The goal (the user,
2026-12-13): battles are fought on the battle map by our battle commanders,
the attacker with the objective its campaign model chose when it attacked,
the defender with the standing orders its campaign model left before ending
its turn. Autoresolve-only campaigns come first (fairness, speed, quality,
cost); this is the next stage.

## Pieces

1. **Attack objective.** An offered `attack`/`besiege` order carries an
   optional `battle_objective` (`eb_ai/battle_objective.py`: goal,
   max_losses_pct, reason) written by the attacking campaign model. Default
   when absent: `decisive_win`.
2. **Standing orders.** In every decision a faction may set, per army
   (character id) or settlement, how it fights if attacked before its next
   turn: `hold`, `preserve_army`, `decisive_win`, `bleed_elites`, with the
   losses it accepts. They live in the faction's controller memory
   (`memory.json`, so they survive a reboot) and are shown back to it each
   turn. Default: `hold` for a garrison, `preserve_army` for a field army
   facing a stronger enemy.
3. **Fight or autoresolve.** At the prebattle panel the harness fights the
   battle when both sides are model factions (or a model faction against
   Eleutheroi, whose side keeps the native battle AI); otherwise autoresolve:
   naval battles, the human player's battles in normal play, and any battle
   whose commanders cannot start.
4. **Two commanders in one campaign battle.** The local faction's army is
   the player side; the other side is taken from the native battle AI as in
   the spectator duels (`--side-models`). One commander process per side,
   Haiku medium (`model_choice.BATTLE_MODEL`), each with its side's
   objective, the same executor, reports and scorer as the battle series.
5. **Return.** Post-battle result, confirm, campaign map ready, then the
   faction's turn continues (the qualified campaign battle return).
   Reinforcements, sallies and multi-army battles join later.
6. **Time.** Battle game time runs per frame; a bound per battle (game
   seconds) and possibly a faster battle frame cap trade model thinking time
   for campaign speed. To be measured.

## Status (2026-12-13)

- Step 1 done: `battle_objectives` and `standing_orders` in the campaign plan
  (`eb_ai/campaign_general.py`), standing orders kept in faction memory, each
  attack outcome records its objective. Replays: Sonnet 5/5, Haiku 4/5 valid
  (wrong entries are now dropped, not refused).
- Step 2 built, first live attempt stopped: session flag `--campaign-battles`
  (bridge build `campaign-battles-v2`: Fight choice, loading-screen continue
  and end of deployment per battle, spectator authority over both sides),
  `eb_ai/campaign_battle.py` (two commanders on the campaign connection, a
  battle fault hands the armies back to the native battle AI). Attacks on a
  model faction or Eleutheroi are fought; marches into enemies and other
  battles stay autoresolved. Sessions that fight battles keep 60 fps.

- First fought campaign battle (2026-12-14, battles-haiku-medium-v3): Saka
  (Haiku medium, decisive_win, "a win gives a second settlement") against the
  rebels at Sulek (hold): 869 vs 363 men, Saka lost 3%, the rebels 96%, engine
  result side 0 won after 763 game seconds (788 s wall, ~100 plans per side).
  The return then failed: the campaign request read the battle map's UI.
  Bridge `campaign-battles-v3` adds `post_battle_return` (the results
  scroll's stock Return) and the driver waits for the campaign map.
- Full loop live (2026-12-14, battles-haiku-medium-v4, bridge v3): Saka's
  model ordered the assault on Sulek (decisive_win, 35% losses accepted),
  the two commanders fought it (Saka won, 792 s), the results screen was
  returned from natively (10.6 s) and the campaign map was back at 21.9 s,
  the settlement occupied and the round continued.
- Battle speed (2026-12-14): a higher frame cap does not speed battles (1.0x
  measured at 120 fps). The native fast-forward does: the HUD's play / ffwd /
  ultra_ffwd call 0xb219b0 with level 1-3 (1x, 2x, 6x); bridge
  `campaign-battles-v4` exposes it as `battle_speed`, session option
  `--battle-speed`. At 2x the Saka assault took 300 s wall instead of ~790 s
  (clock 2.0), same result, 22 plans per side instead of ~100.
- Time limit: with the native limit a campaign battle ended at 2710 game
  seconds with the defender winning (result_raw 3); a Pella assault (2271
  men against 586, wooden gates of 100 hp) stood outside the walls for the
  whole limit, sending 3780 attack orders at units inside and none at a gate.
  Since 2026-12-14 campaign-battle sessions run without the limit: the stock
  preferences key `NO_CAMPAIGN_BATTLE_TIME_LIMIT:TRUE` (parser 0xd2fc18 ->
  0x275cd8c, copied into the battle settings at 0x423b30 +0x17) goes into the
  private preferences copy only. The attacking commander's OBJECTIVE STATUS
  says there is no time limit, shows its progress (last damage dealt, gate
  hit points, losses against the campaign's budget) and asks it to judge in
  every answer whether the objective is still reachable and withdraw the
  whole army if not (walls need siege weapons; only infantry attacks gates
  and works rams, ladders and towers). The judgement is the model's: a fixed
  harness rule (no damage for N minutes) is a poor filter (the user). The
  controller's wall bound (2700 s) withdraws the attacker only as a last
  resort; a battle still running 300 s later faults.
- Siege equipment (2026-12-15, bridge peek-v12): a besieging army is offered
  rams, ladders, siege towers and sapping points at the engine's cost
  (ram 50, ladders 15, tower 65, sapping point 75 build points in the first
  sieges; the army makes its build points every turn). The order is the siege
  scroll's own command (0xb26084, command 7 with the commander's handle) and
  is confirmed in the siege queue (army+0xc8 siege: +0xc settlement, +0x10
  army, +0x208 queue count, items at +0x14). A walled settlement is offered
  for assault only to the army that besieges it with equipment built (built
  counts are bytes on the army, +0xd0..+0xd7). Fought assaults with that
  equipment are not yet qualified live.
- 6x (level 3) cuts battle wall time to 86-491 s but leaves Haiku 7-84 plans
  per battle; casualties rose sharply (Saka won its first assault losing 90%
  of its men, 12% at 2x). 2x is the default to use with Haiku.
- A battle fault hands the non-local army back to the native battle AI and
  withdraws the local faction's army (it has no native battle AI as the
  player side), so a fault costs that battle, never the campaign.
- Battles started by a march into an enemy are fought too, with the default
  objectives (decisive_win / hold).

## Order of work

1. Objective and standing-order fields in the campaign plan, recorded and
   shown, still autoresolved (no game change).
2. One campaign battle fought by two commanders from a fixture, returning to
   the campaign map.
3. All eligible battles of a round fought; measure round time and outcomes
   against autoresolve.
