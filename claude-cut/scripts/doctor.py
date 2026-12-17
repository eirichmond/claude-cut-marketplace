#!/usr/bin/env python3
"""Preflight: check the tools claude-cut needs before a pipeline run.

Exit 0 if everything required is present, 1 otherwise.
"""
import importlib.util
import re
import shutil
import subprocess
import sys

MODULES = {"faster_whisper": "faster-whisper", "numpy": "numpy", "scipy": "scipy",
           "rapidfuzz": "rapidfuzz", "jsonschema": "jsonschema", "yaml": "pyyaml"}


def version_of(cmd: list, pattern: str) -> str | None:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(pattern, out.stdout + out.stderr)
    return m.group(1) if m else "unknown"


def main() -> int:
    bad = []
    for tool, cmd, pat in [("ffmpeg", ["ffmpeg", "-version"], r"version n?([\d.]+)"),
                           ("ffprobe", ["ffprobe", "-version"], r"version n?([\d.]+)"),
                           ("node", ["node", "--version"], r"v([\d.]+)"),
                           ("auto-editor", ["auto-editor", "--version"], r"([\d.]+)")]:
        v = version_of(cmd, pat) if shutil.which(tool) else None
        print(f"{'ok ' if v else 'MISSING'} {tool} {v or ''}".rstrip())
        if not v:
            bad.append(tool)
    for mod, pkg in MODULES.items():
        ok = importlib.util.find_spec(mod) is not None
        print(f"{'ok ' if ok else 'MISSING'} python: {pkg}")
        if not ok:
            bad.append(pkg)
    if bad:
        print("\nMissing: " + ", ".join(bad) + "\nSee README, Install.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
