"""Dinghy: one VM that sleeps when idle and wakes on request.

  python -m dinghy serve [--app PATH] [--idle S] [--mem MIB] [--evict]   boot the VM and serve it until stopped
  python -m dinghy ask "add 1"                              send one request to the guest, waking it if needed
  python -m dinghy sleep | wake | status | stop             control it by hand

All of them take --folder (default .scratch/run), which must be the same for the server and its clients.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dinghy import vm
from dinghy.server import call, serve


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m dinghy", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--folder", type=Path, default=Path(".scratch/run"), help="the run folder")
    commands = parser.add_subparsers(dest="command", required=True)
    server = commands.add_parser("serve", parents=[shared])
    server.add_argument("--app", type=Path, help="your program: a static executable, or a folder holding `app` that "
                        "becomes the guest's filesystem. It gets each request as a line and answers with a line")
    server.add_argument("--idle", type=float, default=5.0, help="seconds without a request before it sleeps")
    server.add_argument("--mem", type=int, default=512, help="guest memory in MiB")
    server.add_argument("--evict", action="store_true", help="also drop the snapshot from the page cache")
    commands.add_parser("ask", parents=[shared]).add_argument("line")
    for name in ("sleep", "wake", "status", "stop"):
        commands.add_parser(name, parents=[shared])
    args = parser.parse_args()

    try:
        if args.command == "serve":
            if not args.idle > 0:
                parser.error("--idle must be more than 0")
            if not vm.ready():
                raise SystemExit("not ready: run `uv run python setup/fetch.py`, then `uv run python setup/check.py`")
            serve(args.folder, args.idle, args.mem, args.evict, args.app)
            return 0
        reply = call(args.folder, f"ask {args.line}" if args.command == "ask" else args.command)
    except (OSError, ValueError, vm.VMError) as error:
        print(f"dinghy: {error}", file=sys.stderr)
        return 1
    status, _, text = reply.partition(" ")
    print(text, file=sys.stdout if status == "ok" else sys.stderr)
    return 0 if status == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
