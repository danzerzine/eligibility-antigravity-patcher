#!/usr/bin/env python3
"""Report gate recognition for downloaded Antigravity binaries.

Exit status is 1 when a signature no longer resolves on a build, so a
scheduled CI job can open an issue after an upstream release.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import manager


TARGETS = {"cli": manager.CLI_GATE, "extension": manager.EXTENSION_GATE}


def scan(path, targets):
    states = {}
    for target in targets:
        try:
            states[target] = manager.gate_status(path, TARGETS[target])[0]
        except Exception:
            states[target] = "error"
    return states


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", help="downloaded binaries to inspect")
    parser.add_argument("--targets", default="cli",
                        help="comma separated gates to check (default: cli)")
    parser.add_argument("--quiet", action="store_true", help="print only broken builds")
    args = parser.parse_args(argv)
    targets = [name for name in args.targets.split(",") if name]
    unknown = [name for name in targets if name not in TARGETS]
    if unknown:
        parser.error(f"unknown target(s): {', '.join(unknown)}")

    broken = 0
    for path in args.files:
        try:
            _, arch = manager.executable_info(path)
        except (OSError, ValueError) as e:
            print(f"broken\tunknown\t{path}\t{e}")
            broken += 1
            continue
        states = scan(path, targets)
        failed = any(state not in ("unpatched", "patched") for state in states.values())
        broken += failed
        if failed or not args.quiet:
            detail = " ".join(f"{target}={state}" for target, state in states.items())
            print(f"{'broken' if failed else 'ok'}\t{arch}\t{detail}\t{path}")
    return 1 if broken else 0


if __name__ == "__main__":
    raise SystemExit(main())
