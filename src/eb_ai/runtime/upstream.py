"""Verify that imported upstream MIT files match their pinned SHA-256 hashes or declared patches."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .config import package_root

ROOT = package_root()


def verify(root: Path = ROOT) -> dict:
    manifest = json.loads((root / "upstream.json").read_text())
    for name, pin in manifest["files"].items():
        local_rel = pin.get("local_path", name)
        patch = manifest.get("patches", {}).get(name)
        expected = patch["local_sha256"] if patch else pin["sha256"]
        actual = hashlib.sha256((root / local_rel).read_bytes()).hexdigest()
        if actual != expected:
            raise RuntimeError(
                "Imported file changed outside declared patches: "
                + name
                + " (declare it in upstream.json with a diff in patches/)"
            )
        if patch and not (root / patch["diff"]).is_file():
            raise RuntimeError("Declared patch has no diff: " + name)
    return {
        "verified_files": len(manifest["files"]),
        "commit": manifest["commit"],
        "declared_patches": list(manifest.get("patches", {})),
    }
