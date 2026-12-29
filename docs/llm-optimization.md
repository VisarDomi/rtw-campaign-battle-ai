# LLM Latency, Caching & Tool-Offloading Engineering

Running 20 autonomous grand-strategy factions plus real-time 3D tactical battles with LLMs requires treating inference latency, token budgets, and failure modes as first-class systems problems.

## 1. Reasoning Effort vs. Wall Latency

Real-prompt probing (86.9 KB static system prompt + 75.5 KB campaign state) established that reasoning tokens dominate interactive latency far more than model size:

| Model / Effort | Wall Latency | Output Tokens | Reasoning Tokens | Playable? |
| --- | ---: | ---: | ---: | --- |
| DeepSeek V4.1 Flash (`max`) | >180 s (timeout) | — | — | No |
| DeepSeek V4.1 Flash (`high`) | 156.6 s | ~9,000+ | ~7,000–10,000 | No |
| DeepSeek V4.1 Flash (`low`) | 104.2 s | ~5,000+ | ~4,800+ | No |
| **DeepSeek V4.1 Flash (`none`)** | **5.64 s** | **194** | **0** | **Yes (default)** |

Sending `reasoning_effort: "none"` directly over our custom HTTP/1.1 streaming client eliminated reasoning-token bloat and brought median battle decisions down to **2.48 s** (`p90: 3.57 s`, `208.9 tok/s`).

## 2. Direct Streaming HTTP Transport (`src/eb_ai/transport/opencode_transport.py`)

Spawning a CLI subprocess per decision adds cold-start, TLS handshake, and process overhead. Replacing it with a direct stdlib OpenAI-compatible HTTP/1.1 streaming transport delivered:
- **Keep-alive connection pooling** (up to 4 idle sockets, 60 s TTL) + cached TLS context.
- **Deterministic prefix-cache routing:** Stable `x-opencode-session` headers grouped by purpose (`campaign:<model>`, shared battle commander session, separate diplomacy proposer/responder/counter sessions) sustain **81.9–84.9% KV-cache hit rates** across multi-hour campaigns.
- **Priority concurrency gate:** Bounded concurrency (`default=4`) where foreground active-turn calls (`priority=0`) preempt speculative background plan-ahead calls (`priority>=10`).
- **Disciplined 429 & failover handling:** Short transient 429s (`Retry-After <= 20 s`) back off cleanly; sustained provider limits (`Retry-After > 20 s`, explicit `retryAfterMs`, or quota exhaustion) persist a provider cooldown in `~/.local/state/eb-ai/provider-limits.json` and fail over automatically to the secondary provider (`Claude Haiku medium`). Non-limit errors never silently fail over.

## 3. Prompt Prefix Stability & Output Compaction

- **Static-first prompt layout:** System prompts are faction-independent (`campaign/rulebook.py:shared_text`), and dynamic turn-varying metadata (like victory countdowns) is strictly kept out of the static prefix block so KV caches stay warm across all 20 factions (`tests/test_prompt_cache.py`).
- **Compact short-ID rendering (`campaign/view.py`):** Every legal action is rendered on a single compact line with a short ID (`a1`, `b3`, `r2`), mapped back deterministically to native RPCs before execution.
- **Diff-based battle edits (`battle/battle_answer.py`):** Battle commanders never regenerate their full army plan each interval. They emit compact edits (`keep`, changed `groups`, targeted `reflexes`) — cutting median battle output from **510 tokens -> 193 tokens** and halving decision latency (**5.03 s -> 2.48 s**).
- **Schema repair with feedback:** Minor model formatting slips (omitted optional `note`, `halt` vs `hold` alias, scalar `unit_ids`, invalid optional sub-orders) are normalized or dropped cleanly with structured feedback on the next prompt instead of aborting an entire plan.

## 4. Deterministic Tool Offloading

A core design principle of the harness is **never spending LLM tokens on arithmetic, rule lookups, or low-level retries**:

| Concern | Handled Deterministically By | Why |
| --- | --- | --- |
| Settlement finances & deficits | `campaign/ledger.py`, `campaign/advisor.py` | Sums native per-settlement ledger rows; forecasts next-turn treasury & tax brackets without model arithmetic errors. |
| Routine tax & construction queues | `campaign/city_policies.py` | Model sets high-level settlement policy once; harness maintains tax rules and build priorities every turn. |
| Invalid orders / unreachable moves | `campaign/validation.py`, `campaign/controller_helpers.py` | Simulates population floors, recruitment/build queue caps, treasury balance, and charted land-link connectivity before sending any RPC to the game. |
| Speculative turn latency hiding | `campaign/ahead.py`, `campaign/controller_ahead.py` | Plans each faction's next turn in the background right after its turn finishes; automatically invalidates and replans only if another faction attacks, besieges, or disturbs its border before its turn arrives. |
| Siege routing & stuck units | `rome_ai/town_graph.py`, `battle/executor.py`, `battle/battle_objective.py` | Extracts native street & stone-wall graphs, reroutes stuck attackers, detects unwinnable infantry-vs-horse-archer chases, and dynamically accelerates quiet movement phases to 6x. |
