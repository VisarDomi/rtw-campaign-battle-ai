# Third-Party Notices

This repository incorporates and builds upon MIT-licensed components from:

## `rome-battle-ai`
- **Repository:** https://github.com/Cegli865/rome-battle-ai
- **Pinned Commit:** `5ed9233bc9f5064b5fa482c4f92f1fbe207f149d`
- **License:** MIT (full original text in `docs/UPSTREAM_LICENSE`)
- **Included Files:**
  - `src/rome_ai/*.py` (tactical battle description, plan schema, executor, town-graph, terrain, protocol)
  - `native/include/minijson.h` (minimal C JSON parser)
  - `docs/rules.md`, `docs/strategy.md` (reference battle rules and tactical strategy)
- **Declared Local Patches:** All modifications against the pinned upstream commit are tracked cryptographically in `upstream.json`, documented as unified diffs under `patches/`, and verified automatically in CI (`tests/test_upstream_manifest.py`).

## Game Assets Disclaimer
This repository contains **no** copyrighted game binaries, textures, audio, unit definitions, or mod assets from *Rome: Total War*, *Alexander*, or *Europa Barbarorum*. Users must supply their own legally owned local installation configured via `EB_GAME_DIR`.
