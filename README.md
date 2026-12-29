# RTW Campaign & Battle AI

[![CI](https://github.com/VisarDomi/rtw-campaign-battle-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/VisarDomi/rtw-campaign-battle-ai/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

An autonomous **grand-strategy campaign AI** and **real-time 3D tactical battle AI** for *Rome: Total War: Alexander* / *Europa Barbarorum 1.2*, built on a reverse-engineered **Win32 x86 C DLL native bridge** and an **async Python LLM orchestration engine**.

- **Zero screenshots, zero pixel scraping, zero synthetic clicks:** All observation and control run through direct x86 engine memory reads and native Win32 function calls over a low-latency localhost JSON-line IPC bridge.
- **Honest fog of war & strict fairness:** Every AI faction sees only what the engine natively reveals to that faction, plays under human rules (no engine AI income grants, no AI-only script buffs), and runs all 20 playable factions autonomously.
- **Reasoning in the LLM, bookkeeping in deterministic code:** Financial ledgers, recruitment/building validation, persistent city policies, street/wall graph extraction, stuck-unit rerouting, and dynamic 6x battle speed control are handled deterministically in Python/C so the LLM focuses strictly on strategy and tactics.
- **Proven at scale:** Completed a **100-round full 20-faction campaign** (`40.5 s/round`, `~$0.06/round` list-equivalent, `0` failed calls) and **61 rounds of live real-time 3D battlefield campaigns** (`2.48 s` median battle decision, `193` median output tokens, `81.9–84.9%` prompt KV-cache hit rate).

---

## System Architecture

```mermaid
flowchart LR
    subgraph Game["Win32 x86 Game Process (Wine / Proton)"]
        Engine["RTW: Alexander / EB 1.2 Engine"]
        DLL["Injected C Bridge DLL<br/>(native/src/*.c)"]
        Engine <-->|"Direct Memory Reads &<br/>Native __thiscall/__fastcall Hooks"| DLL
    end

    subgraph Harness["Async Python Orchestrator (src/eb_ai)"]
        Campaign["Campaign Controller<br/>(20 Factions, Speculative Plan-Ahead,<br/>Multi-Turn Diplomacy, Checkpoints)"]
        Battle["Real-Time Battle Arena<br/>(Dual Autonomous Commanders,<br/>Diff-Based Plan Edits & Reflexes)"]
        Tools["Deterministic Tools<br/>(Ledger, Advisor, Policy Engine,<br/>Land-Link & Queue Sim, Street Graph)"]
        Store["Durable SQLite Store<br/>(Transport, Plans, Memory, Receipts)"]
        Campaign <--> Tools
        Battle <--> Tools
        Campaign <--> Store
        Battle <--> Store
    end

    subgraph Transport["LLM Transport Layer (src/eb_ai/transport)"]
        HTTP["Direct HTTP/1.1 Keep-Alive Stream<br/>(Priority Gate + Prefix Cache Routing)"]
        Failover["Multi-Provider Failover<br/>(DeepSeek V4.1 Flash -> Claude Haiku)"]
        HTTP <--> Failover
    end

    DLL <-->|"Localhost TCP JSON-Line IPC<br/>(TCP_NODELAY + UDP Event Wakeup)"| Campaign
    DLL <-->|"Real-Time Tick & Order Stream"| Battle
    Campaign <--> HTTP
    Battle <--> HTTP
```

---

## Measured Engineering Results

### Campaign Throughput & Cost Progression (All 20 Playable Factions)

| Stage / Configuration | Wall Time / Round | Model Calls / Round | Failed Calls | Est. List Cost / Round | Notes |
| --- | ---: | ---: | ---: | ---: | --- |
| Baseline (Haiku medium, synchronous) | 594.0 s | 21.6 | 2 | $0.129 | Unoptimized catalog + serial turns |
| + Speculative plan-ahead & batch reads | 337.7 s | 8.8 | 0 | $0.055 | Background lookahead + disturbance invalidation |
| **DeepSeek V4.1 Flash (`effort: none`) + direct HTTP + bridge speedups** | **40.5 s** | **~20** | **0** | **~$0.062** | **Completed full 100-round campaign (20/20 factions)** |

### Real-Time 3D Battlefield Campaign Progression (Dual Autonomous Commanders)

Every non-rebel campaign battle fought live on the 3D battlefield by two LLM commanders with no battle time limit:

| Campaign Pass Snapshot | Rounds Completed | Validated Battle Calls | Median / p90 Latency | Median Output Tokens | Decode Speed | Prompt Cache Hit | Battle Faults |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Initial battle pass (`v14`) | 1 | 488 | 5.29 s / — | 325 | — | 77.5% | 1 |
| + Diff-based edit compaction (`v17`) | 3 | 834 | 3.12 s / — | 235 | — | 84.9% | 0 |
| + Native stone-wall graph & rerouting (`v22`) | 14 (cumulative 33) | 2,346 | 2.79 s / — | 238 | 195.6 tok/s | 84.0% | 0 |
| + Quiet-withdraw & stuck-unit kicks (`v26`) | 7 (cumulative 55) | 1,155 | 2.60 s / 3.75 s | 197 | 204.0 tok/s | 83.3% | 0 |
| **Latest pass (`v27`, 61/100 rounds)** | **6 (cumulative 61)** | **1,171** | **2.48 s / 3.57 s** | **193** | **208.9 tok/s** | **81.9%** | **0** |

See [docs/benchmarks.md](docs/benchmarks.md) for full run breakdowns and coached-vs-native strategic benchmarks.

---

## Key Technical Highlights

### 1. Modular Win32 x86 Native Bridge (`native/`)
- Split into 6 clean C11 translation units (`bridge_core.c`, `bridge_battle.c`, `bridge_hooks.c`, `bridge_campaign_read.c`, `bridge_campaign_actions.c`, `bridge_ipc.c`) cross-compiled with MinGW `i686-w64-mingw32-gcc` (`-Wall -Wextra`).
- **Safety & ABI discipline:** Verifies the exact executable SHA-256 and 100+ byte-level instruction anchors before installing any hook; preserves x87/SSE state via `fxsave`/`fxrstor` across every game-thread callback; verified at all four legacy 4-byte stack alignments (`native/tests/abi_check.c`); includes a Vectored Exception Handler (VEH) for crash backtrace capture.
- **Native engine performance patches:** Replaces the stock per-frame `Sleep(10)` device-check stall, accelerates campaign map vertex welding via an exact spatial grid (saving ~3.5 s per campaign load, verified byte-identical across 472 meshes), and replaces an MMX path-map zeroing loop with `rep stosb` (~1.8x faster).
- **Zero-copy IPC responsiveness:** Uses `TCP_NODELAY` plus a non-blocking loopback UDP wakeup socket to eliminate Nagle/poll latency between game ticks and Python RPCs.

### 2. Deterministic Tool Offloading (`src/eb_ai/campaign/`, `src/eb_ai/battle/`)
- **Campaign accounting & simulation:** Native per-settlement ledger rows (`campaign/ledger.py`), deterministic advisor checklists (`campaign/advisor.py`), persistent city tax/construction policies (`campaign/city_policies.py`), pre-execution simulation of settlement population floors, build/recruit queue caps, and charted land-link reachability (`campaign/validation.py`, `campaign/controller_helpers.py`).
- **Real-time battle micro:** Extracts native Alexander street and stone-wall graphs (`walls_raw`) for siege pathing (`rome_ai/town_graph.py`), enforces diff-based plan edits (`battle/battle_answer.py`) instead of regenerating full army plans every tick, detects stalled attacks/unreachable chases, kicks stuck units, and dynamically regulates 1x/2x/6x battle speed (`battle/battle_objective.py`).
- **Multi-turn LLM diplomacy (`campaign/diplomacy.py`):** Structured offer/counter/accept/reject negotiations with free-form diplomatic messages applied natively through engine proposal setters.

### 3. Low-Latency LLM Transport & Durability (`src/eb_ai/transport/`, `src/eb_ai/storage/`)
- **Direct OpenAI-compatible HTTP/1.1 streaming (`transport/opencode_transport.py`):** Keep-alive connection pool, cached TLS context, deterministic session routing (`x-opencode-session`) achieving **82–85% KV-cache hit rates**, priority concurrency gate (foreground turns preempt background plan-ahead calls), and persistent provider rate-limit cooldowns with automatic failover.
- **Static-prefix prompt architecture (`campaign/rulebook.py`, `campaign/view.py`):** Faction-independent shared system prompt + static-first per-faction user prefix + compact short-ID action rendering.
- **Crash-safe persistence (`storage/session_store.py`, `campaign/checkpoint.py`):** Durable SQLite databases for transport streams and controller state, verified native save checkpoints (confirming native save result code + save sequence + UI acknowledgment), and optional preemptible low-priority GPU lease coordination (`runtime/resource_lease.py`).

---

## Repository Structure

```text
├── native/
│   ├── include/                # x86 engine offsets (alexander.h), internal ABI header, minijson.h
│   ├── src/                    # 6 modular Win32 x86 C bridge compilation units
│   └── tests/                  # Win32 x86 stack-alignment & FPU ABI verification harness
├── src/
│   ├── eb_ai/
│   │   ├── transport/          # Direct HTTP streaming, prefix caching, concurrency gate, failover
│   │   ├── battle/             # Dual-commander battle arena, diff-based plan edits, siege briefing
│   │   ├── campaign/           # Modular campaign controller, advisor, ledger, diplomacy, checkpoints
│   │   ├── runtime/            # Config, MinGW DLL builder, PE patcher, session & GPU lease manager
│   │   └── storage/            # Durable SQLite session store & atomic JSON receipts
│   └── rome_ai/                # Upstream MIT tactical battle core (hash-verified via upstream.json)
├── patches/                    # Declared unified diffs against upstream rome-battle-ai
├── tools/                      # Campaign runner, watcher, metrics analyzer, decision replay (+ probes/)
├── tests/                      # 600 offline unit tests (no game binary or API keys required)
└── docs/                       # Architecture, native bridge, LLM optimization, benchmarks & rulebook
```

---

## Quickstart & Verification

### 1. Install & Run the Full Offline Test Suite (No Game Binary Required)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# Run all 600 unit tests (includes upstream SHA-256 verification and in-process C SHA-256 parity)
python -m unittest discover -s tests -v
```

### 2. Cross-Compile the Win32 x86 Native Bridge DLL

Requires `gcc-mingw-w64-i686-win32` (Debian/Ubuntu: `sudo apt install gcc-mingw-w64-i686-win32`) and a legally owned local *Rome: Total War: Alexander* / *Europa Barbarorum 1.2* installation pointed to by `EB_GAME_DIR`:

```bash
export EB_GAME_DIR="/path/to/EB"
eb-ai build-bridge --executable "$EB_GAME_DIR/RomeTW-ALX.exe" --output build/bridge
```

### 3. Configuration

All machine paths and optional integrations are controlled via environment variables (see [`config/campaign-ai.example.json`](config/campaign-ai.example.json)):

| Variable | Purpose |
| --- | --- |
| `EB_GAME_DIR` | Local *Rome: Total War: Alexander* / *EB 1.2* installation root |
| `EB_RUNTIME_DIR` | Local untracked directory for sessions, checkpoints, and builds |
| `EB_MINGW_CC` | Path to `i686-w64-mingw32-gcc-win32` (auto-detected on `PATH` if unset) |
| `EB_AI_OPENCODE_CONCURRENCY` | Max concurrent LLM requests (default `4`, foreground prioritized) |
| `EB_AI_NO_FAILOVER` | Set to `1` to disable automatic cross-provider failover during benchmarks |
| `EB_GPU_LEASE_FILE` / `EB_GPU_LEASE_URL` | Optional external GPU lease coordinator for preemptible low-priority runs |

---

## Documentation

- [System Architecture](docs/architecture.md) — End-to-end data flow, IPC protocol, fog-of-war & fairness model
- [Win32 x86 Native Bridge](docs/native-bridge.md) — Reverse engineering, modular C structure, ABI safety & engine patches
- [LLM Latency & Cost Optimization](docs/llm-optimization.md) — Prefix caching, reasoning-effort probing, compaction & tool offloading
- [Benchmarks & Run Progression](docs/benchmarks.md) — Full 100-round campaign & 61-round real-time battle telemetry
- [Campaign Battle Handoff](docs/campaign-battles.md) — Seamless campaign-to-3D-battle execution & post-battle return
- [Multi-Turn Diplomacy Design](docs/diplomacy-design.md) — Structured negotiation protocol & human-seat delayed responses

---

## Attribution & Legal Notice

- Incorporates MIT-licensed tactical battle components (`src/rome_ai/`, `native/include/minijson.h`, `docs/rules.md`, `docs/strategy.md`) derived from [Cegli865/rome-battle-ai](https://github.com/Cegli865/rome-battle-ai) (`commit 5ed9233`). All upstream hashes and local diffs are cryptographically tracked in [`upstream.json`](upstream.json) and verified in CI; see [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
- **No copyrighted game assets** (*Rome: Total War*, *Alexander*, or *Europa Barbarorum* binaries, textures, audio, scripts, or unit definitions) are included in this repository.
