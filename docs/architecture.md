# System Architecture

`rtw-campaign-battle-ai` controls both the **turn-based grand-strategy campaign** (all 20 playable factions) and **real-time 3D tactical battles** (single-opponent or dual autonomous commanders) inside *Rome: Total War: Alexander* / *Europa Barbarorum 1.2* without using screenshots, OCR, or synthetic mouse/keyboard input.

## 1. Three-Layer Topology

1. **Game Process (Win32 x86 under Wine/Proton)**
   - Runs a clean read-only view of the game installation with an isolated Wine prefix, private preferences, and private save directory (`src/eb_ai/runtime/session.py`).
   - An opt-in PE import entry (`src/eb_ai/runtime/pe.py`) loads `eb_battle_ai.dll` at process start without replacing any DirectX/system DLL.

2. **Injected Native C Bridge (`native/src/*.c`)**
   - Hooks exact, SHA-256-verified engine call sites on the game thread.
   - Exposes a newline-delimited JSON TCP server on `127.0.0.1:<port>` using `TCP_NODELAY` and a non-blocking loopback UDP wakeup socket to eliminate polling stalls.
   - Executes all engine memory reads and native `__thiscall`/`__fastcall` calls strictly on the game thread (via a subclassed window message pump for campaign RPCs and the battle tick hook for real-time combat).

3. **Async Python Orchestration Engine (`src/eb_ai/`)**
   - **`campaign/`** — Modular `CampaignController` (`controller.py`, `controller_helpers.py`, `controller_catalog.py`, `controller_exec.py`, `controller_ahead.py`) managing faction turns, native catalog reads, deterministic validation, speculative plan-ahead, multi-turn diplomacy, and verified checkpoint saves.
   - **`battle/`** — Real-time `Arena` and `CodexGeneral` commanders producing compact diff-based `BattleAnswer` edits every few seconds, executed between LLM calls by the tactical executor (`rome_ai/executor.py` + `battle/executor.py`) and deterministic micro alerts (`battle/battle_objective.py`).
   - **`transport/`** — Direct HTTP/1.1 keep-alive streaming gateway (`opencode_transport.py`), priority concurrency queue, prefix-cache session routing, and cross-provider rate-limit failover (`model_choice.py`).
   - **`storage/`** — Durable per-session SQLite stores (`session_store.py`) and atomic JSON receipts (`receipt.py`).
   - **`runtime/`** — Reproducible MinGW DLL builder (`build.py`), isolated session supervisor (`session.py`), upstream SHA-256 verifier (`upstream.py`), and optional preemptible GPU lease coordinator (`resource_lease.py`).

## 2. Campaign Turn Lifecycle

Each faction turn executes a strict, auditable state machine:

```mermaid
stateDiagram-v2
    [*] --> AwaitTurn: Faction Start Hook Fires
    AwaitTurn --> Catalog: Read Native Cities, Armies, Agents, Diplomacy, Ledger
    Catalog --> Decide: Reuse Speculative Plan-Ahead or Call LLM
    Decide --> Validate: Deterministic Pre-Check (Gold, Pop Floor, Queue Cap, Land-Link)
    Validate --> Execute: Batch Static Orders & Dispatch Native Engine Calls
    Execute --> Battle: Prebattle Encounter (Optional Real-Time 3D Fight)
    Battle --> Execute: Return to Interactive Map & Settle Occupation
    Execute --> CityPolicies: Apply Persistent Settlement Tax & Build Policies
    CityPolicies --> PlanAhead: Launch Background Next-Turn Lookahead
    PlanAhead --> EndTurn: Native End-Turn Gate + Verified Checkpoint Save
    EndTurn --> [*]
```

### Strict Correctness & Anomaly Policy
- **No silent skips or unexplained timeouts:** Every wait terminates only on a proven native outcome. Unexplained stalls, mismatched save sequences, or unexpected engine states raise `UnexplainedStop` (`src/eb_ai/campaign/anomaly.py`) with full structured diagnostic evidence.
- **No post-reboot mutation replay:** Interrupted sessions reconcile pre-boot state cleanly and resume strictly from the last verified native checkpoint (`AI_baseline_round_N.sav`) with exact remaining turn budget.
- **Frozen harness snapshots:** Long runs freeze an immutable SHA-256-pinned copy of `src/eb_ai/`, `src/rome_ai/`, `tools/`, and `docs/rules.md` into the session directory so ongoing development edits never mutate an in-flight campaign.

## 3. Honest Fog of War & Fairness Guarantees

- **Per-faction visibility:** All enemy armies, agents, settlements, and map tiles are filtered natively in `bridge_campaign_read.c` through the viewing faction's own fog-of-war buffer and detection rules (`copy_faction_fog`, `passive_character_visible`, `visible_campaign_target`).
- **Human-parity rules:** Under the hotseat controller, model factions are marked as the active local faction during their turn. The bridge withholds the engine's AI-only per-settlement income bonus (`fair_ai_income` hook at `0x515A54`), and EB's AI-only script buffs do not fire for them — meaning model factions play under the exact same economic and penalty rules as a human player.

## 4. Durable Storage Schema

Each session stores records in two WAL-mode SQLite databases (`src/eb_ai/storage/session_store.py`):
- `campaign-transport/transport.sqlite` — Full ordered wire stream (`stream`), individual RPC request/reply/timing pairs (`requests`), and phase timings (`timings`).
- `campaign-controller/controller.sqlite` — Structured document store (`documents`) keyed by logical path (per-faction turn states, LLM prompts/receipts, battle streams, negotiation transcripts, and faction memory).
