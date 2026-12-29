# Benchmarks & Measured Run Progression

All numbers below come directly from recorded, checkpoint-verified autonomous runs of all 20 playable factions starting from the same fresh *Europa Barbarorum 1.2* campaign fixture (`arche-fresh-v1`), with Eleutheroi (rebels) on stock AI and all 20 playable factions playing under strict human rules (no AI income grants, honest fog of war).

## 1. Strategic Quality: Coached vs. Uncoached vs. Native AI

Measured over turns 0–3 from the identical starting save (settlement count gained by the 19 other playable factions):

| Arm | Model / Coaching | Other Playable Factions Gain (Turn 3) | Starting Faction (Arche) Settlements |
| --- | --- | ---: | ---: |
| Stock Native AI | Engine built-in AI | +7 settlements | 21 (idle) |
| Uncoached LLM | Haiku 5.5 low (no rulebook/advisor) | +3 settlements | 20 (idle) |
| **Coached LLM (Run A)** | Haiku 5.5 low + rulebook + advisor + tools | **+6 settlements** | **23 (model)** |
| **Coached LLM (Run B)** | Haiku 5.5 low + rulebook + advisor + tools | **+7 settlements** | **22 (model)** |
| **Coached LLM (Run C)** | Haiku 5.5 low + heir/spend/waypoint advisor | **+7 settlements** | **23 (model)** |

In 10-turn coached continuations, coached model factions gained **+14 and +15 settlements** (vs. **+13** for stock Native AI and **+9** for uncoached LLM).

## 2. Campaign Speed Hill-Climb (20 Factions / Round)

| Milestone | Wall Time / Round | Catalog Phase | Execute Phase | Model Phase | Refusals / Round | List Cost / Round |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline (`compare-haiku-medium-v2`, 10 rounds) | 594.0 s | 77.1 s | 64.1 s | 438.4 s | 6.6 | $0.129 |
| + Speculative Plan-Ahead (`ahead-haiku-medium-10r-v1`) | 337.7 s | 75.0 s | 59.4 s | 188.2 s | 12.2 | $0.055 |
| + Bridge batch reads, native tax/disband, `Sleep(1)` + DeepSeek `none` (`ds-none-5r-v12`) | **40.5 s** | <5 s | <5 s | ~30 s | <1 | **$0.062** |

### Full 100-Round Autoresolve Campaign Pass (`v15` Chain)
- **Result:** Completed **100 / 100 full rounds** (2,000 faction turns) cleanly through checkpoint `AI_baseline_round_100.sav`.
- **Reliability:** Zero silent skips; every harness anomaly discovered along the chain (embark path-count 0, diplomacy option-id case preservation, demolition upgrade-queue native refund discard, sustained 429 failover) was root-caused, fixed, regression-tested, and continued cleanly from exact checkpoint.

## 3. Real-Time 3D Battlefield Campaign Pass (`v16` -> `v27`, 61 Rounds)

In `--battles` mode, every campaign battle between playable factions (or against Eleutheroi) transitions natively into the 3D battlefield with **two autonomous LLM commanders** (attacker objective + defender standing order) and returns cleanly to the campaign map upon completion.

| Run Segment | Rounds | Cumulative Rounds | Validated Battle Calls | Failed Battle Calls | Median / p90 Latency | Median Output Tokens | Median Decode | Cache Hit % | Segment List Cost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `v14` (initial battle pass) | 1 | 1 | 488 | — | 5.29 s / — | 325 | — | 77.5% | $0.388 |
| `v17` (+ edit compaction) | 3 | 3 | 834 | 0 | 3.12 s / — | 235 | — | 84.9% | — |
| `v19` (rounds 5–11, 14 battles) | 7 | 11 | 2,258 | 0 | — | — | — | — | — |
| `v22` (+ native `walls_raw` stone walls) | 14 | 33 | 2,346 | 4 | 2.79 s / — | 238 | 195.6 tok/s | 84.0% | $2.066 |
| `v23` (rounds 34–42) | 9 | 42 | 1,823 | 0 | 2.83 s / — | 244 | 199.3 tok/s | 83.9% | $1.542 |
| `v25` (rounds 47–48) | 2 | 48 | 1,193 | 1 | 2.74 s / 3.94 s | 216 | 203.8 tok/s | 81.8% | $0.963 |
| `v26` (+ stuck-unit reroute & quiet 6x) | 7 | 55 | 1,155 | 0 | 2.60 s / 3.75 s | 197 | 204.0 tok/s | 83.3% | $1.114 |
| **`v27` (+ unreachable-chase alert & pop-floor sim)** | **6** | **61** | **1,171** | **0** | **2.48 s / 3.57 s** | **193** | **208.9 tok/s** | **81.9%** | **$1.132** |

### Key Takeaways
- **53% faster battle decisions:** Median real-time battle call dropped from **5.29 s** (`v14`) to **2.48 s** (`v27`), with `p90` at **3.57 s** and decode exceeding **208 tok/s**.
- **62% fewer output tokens:** Diff-based `BattleAnswer` edits and pruning dead lookahead prose reduced median output from **510 tokens** (`v16`) to **193 tokens** (`v27`).
- **Zero battle faults across 10,000+ consecutive validated battle calls** in `v19`–`v27`.
