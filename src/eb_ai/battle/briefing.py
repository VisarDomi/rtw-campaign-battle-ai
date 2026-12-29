"""Classic EB capabilities around the pinned reference's battle briefing.

The Remastered reference delegates siege crews to native AI. Alexander keeps
those crews under the model's controller. Replace that policy everywhere it
appears instead of appending a contradictory instruction to the prompt.
"""
from rome_ai.general import system_prompt as reference_system_prompt


REFERENCE_CREWS = (
    "Units carrying a RAM / LADDERS / A SIEGE TOWER are commanded by the game's own AI, "
    "which uses the equipment by itself (marked COMMANDED BY THE GAME'S AI, your orders "
    "to them are ignored); they become yours once the equipment is used, dropped or "
    "destroyed - with ladders / a siege tower once the men are up on the wall. In siege "
    "battles the game's AI also fires the artillery (onagers, catapults, ballistas) until "
    "its ammunition runs out. "
)
REFERENCE_RULE = (
    "- Siege equipment (rams, ladders, siege towers) is used by the game's own AI: the "
    "units carrying it are not under your command (marked COMMANDED BY THE GAME'S AI) "
    "until the equipment is used, dropped or destroyed - with ladders or a siege tower, "
    "once the men are up on the wall. In siege battles the game's AI also fires your "
    "artillery until its ammunition runs out; the artillery advice applies to it only "
    "once it is yours."
)
REFERENCE_STRATEGY = (
    "- When the game's AI uses your siege equipment, plan the rest of the army around "
    "it: follow up through the gates and wall sections it opens, and put those units "
    "into your attacking groups once they are yours."
)
DIRECT_CREWS = (
    "You directly command your siege equipment crews and artillery whenever their "
    "unit report does not mark them COMMANDED BY THE GAME'S AI. Give those crews "
    "explicit tasks and coordinate their protection and follow-up troops. Use only "
    "the orders the connected bridge permits. An issued equipment order is not "
    "proof of a breach or wall traversal: verify actual door health, unit actions "
    "and positions. "
)
DIRECT_STRATEGY = (
    "- Command your siege crews explicitly and protect their approach. Independent "
    "groups may approach different gates or wall sections, including all four "
    "sides when the actual map, available equipment and balance of forces support "
    "it. Stage groups along reachable routes and coordinate their attacks; keep "
    "enough force at each approach. Follow through only after an opening or wall "
    "entry is observed."
)


LOOKAHEAD_REQUIRED = (
    "Look-ahead (required in every group): three entries, for 2, 5 and 10 s from now - what you expect the group to "
    "face or do by then, and the reflex that answers it (null when nothing needs answering). Extra reflexes not tied "
    "to a moment go in the group's reflexes list."
)
LOOKAHEAD_OPTIONAL = (
    "Reflexes (optional): put any conditional or timed reaction directly in a group's reflexes list "
    '(use event.type="after" for timed steps); do not write lookahead prose.'
)


def system_prompt(rules: str, briefing: str | None = None, strategy: str = "", edit_answers: bool = False) -> str:
    rules = rules.replace(REFERENCE_RULE, '- ' + DIRECT_CREWS.strip())
    strategy = strategy.replace(REFERENCE_STRATEGY, DIRECT_STRATEGY)
    prompt = reference_system_prompt(rules, briefing, strategy)
    if prompt.count(REFERENCE_CREWS) != 1:
        raise ValueError('Reference siege ownership instructions changed; review the EB adapter')
    prompt = prompt.replace(REFERENCE_CREWS, DIRECT_CREWS, 1)
    if edit_answers:
        if prompt.count(LOOKAHEAD_REQUIRED) != 1:
            raise ValueError('Reference look-ahead instructions changed; review the EB adapter')
        prompt = prompt.replace(LOOKAHEAD_REQUIRED, LOOKAHEAD_OPTIONAL, 1)
    return prompt
