"""Build the modular Win32 x86 native bridge DLL using a MinGW cross-compiler."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import subprocess

from .config import mingw_compiler, package_root
from .profile import generate

NATIVE_SOURCES = (
    "native/src/bridge_core.c",
    "native/src/bridge_battle.c",
    "native/src/bridge_hooks.c",
    "native/src/bridge_campaign_read.c",
    "native/src/bridge_campaign_actions.c",
    "native/src/bridge_ipc.c",
)
NATIVE_HEADERS = (
    "native/include/bridge_internal.h",
    "native/include/alexander.h",
    "native/include/eb_script.h",
    "native/include/minijson.h",
)


def build(source: Path, output: Path) -> dict:
    package = package_root()
    output = output.absolute()
    if output.resolve() != output:
        raise ValueError("Native build path must not traverse aliases")
    output.mkdir(parents=True, exist_ok=False)
    profile = generate(source, output / "profile.h")
    inputs = output / "source"
    inputs.mkdir()
    source_files = [
        *(package / rel for rel in NATIVE_SOURCES),
        *(package / rel for rel in NATIVE_HEADERS),
        Path(__file__),
        Path(__file__).with_name("profile.py"),
        Path(__file__).with_name("pe.py"),
    ]
    sources: dict[str, str] = {}
    c_inputs: list[Path] = []
    for path in source_files:
        captured = inputs / path.name
        shutil.copy2(path, captured)
        captured.chmod(0o444)
        sources[path.name] = hashlib.sha256(captured.read_bytes()).hexdigest()
        with captured.open("rb") as stream:
            os.fsync(stream.fileno())
        if path.suffix == ".c":
            c_inputs.append(captured)
    (output / "profile.h").chmod(0o444)
    with (output / "profile.h").open("rb") as stream:
        os.fsync(stream.fileno())
    descriptor = os.open(inputs, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)

    compiler = mingw_compiler()
    dll = output / "eb_battle_ai.dll"
    command = [
        str(compiler),
        "-std=gnu11",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Wno-unused-function",
        "-static-libgcc",
        "-shared",
        "-Wl,--no-insert-timestamp",
        "-I" + str(output),
        "-I" + str(inputs),
        "-B" + str(compiler.parent) + "/",
        *[str(c) for c in c_inputs],
        "-o",
        str(dll),
        "-lws2_32",
        "-ladvapi32",
        "-luser32",
    ]
    defines = [d for d in os.environ.get("EB_AI_BRIDGE_DEFINES", "").split() if d.replace("_", "").isalnum()]
    command[1:1] = ["-D" + d for d in defines]
    subprocess.run(
        command,
        env={**os.environ, "PATH": str(compiler.parent) + ":" + os.environ.get("PATH", "")},
        check=True,
        timeout=90,
    )
    import pefile

    pe = pefile.PE(str(dll))
    exports = {x.name for x in pe.DIRECTORY_ENTRY_EXPORT.symbols}
    if pe.FILE_HEADER.Machine != 0x14C or b"EB_AI_BridgeVersion" not in exports:
        raise RuntimeError("Expected an x86 bridge DLL/export")
    dll.chmod(0o444)
    with dll.open("rb") as stream:
        os.fsync(stream.fileno())
    combined_source = hashlib.sha256(
        "\n".join(f"{name}:{sources[name]}" for name in sorted(sources) if name.endswith((".c", ".h"))).encode()
    ).hexdigest()
    result = {
        "dll": str(dll),
        "sha256": hashlib.sha256(dll.read_bytes()).hexdigest(),
        "source_sha256": combined_source,
        "profile": profile,
        "command": command,
        "sources": sources,
        "game_executed": False,
        "native_control_qualified": False,
    }
    from ..storage.receipt import atomic_json

    atomic_json(output / "build.json", result)
    return result
