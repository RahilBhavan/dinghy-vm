"""How much host memory does sleeping an idle VM give back, and what does it cost the next request?

  python -m dinghy.report [--rounds N] [--mem MIB] [--touch MIB] [--asleep S] [--trial]

Runs three ordinary Dinghy servers side by side, each with its own VM: one never sleeps, one sleeps and leaves its
snapshot in the page cache, one sleeps with --evict. A server per condition, because a VM's memory depends on how it
was last woken. Each round visits all three, in a rotating order, so a busy moment on the machine hits all of them.
Raw rows go to .scratch/report-<time>.jsonl as they are measured. The summary goes to stdout.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from statistics import median

from dinghy.server import address
from dinghy.vm import FIRECRACKER, MIB, claim, ready

REPO = Path(__file__).resolve().parents[1]
AWAKE, KEPT, EVICTED = CONDITIONS = ("awake", "asleep, cache kept", "asleep, evicted")
REPLY_S = 120.0  # give up on a server that has not answered by then
LIMITS = """\
- Left out of the host total: page tables, KVM's own records, the Firecracker program (part of RssFile), the snapshot's
  small state file, anything in swap, and the Python server, which stays while the VM sleeps.
- Cached snapshot pages are RAM in use, but Linux can take them back when something else needs them, so "cache kept"
  means nobody dropped it, not that all of it is still there. The table shows how much was.
- The request is `touch {touch}`: the guest frees its {touch} MiB and writes one byte in every page of a new {touch} MiB.
  So it uses many pages, but it never reads back what the guest had stored.
- Those pages are almost all zeros, which compress very well. On a compressing file system, real data may take longer
  to save, and to read back after eviction.
- One guest program with no disk or network, one machine, one run."""


def ask(folder: Path, line: str) -> tuple[str, float]:
    """One line to the server. Returns the answer, and the ms from just before connecting to the first byte back."""
    with address(folder) as path, socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(REPLY_S)
        start = time.perf_counter()
        sock.connect(path)
        sock.sendall(line.encode() + b"\n")
        first = sock.recv(1)
        ms = (time.perf_counter() - start) * 1e3
        with sock.makefile("rb") as stream:
            reply = (first + stream.readline()).decode().strip()
    if not reply.startswith("ok "):
        raise RuntimeError(f"{line!r} got {reply!r}")
    return reply.removeprefix("ok "), ms


def process_memory(pid: int) -> dict:
    """Bytes of the Firecracker process in RAM: all, anonymous, file-backed. And what was swapped out."""
    fields = dict(line.split(":", 1) for line in Path(f"/proc/{pid}/status").read_text().splitlines())
    names = {"rss": "VmRSS", "anon": "RssAnon", "file": "RssFile", "swap": "VmSwap"}
    return {short: int(fields[name].split()[0]) * 1024 for short, name in names.items()}


def cached(folder: Path) -> int:
    """Bytes of the server's snapshot memory files that are in the host's page cache."""
    files = list(folder.glob("dinghy-vm-*/snap-*/memory"))
    if not files:
        return 0
    out = subprocess.run(["fincore", "--bytes", "--raw", "--noheadings", "-o", "RES", *files],
                         check=True, capture_output=True, text=True).stdout
    return sum(map(int, out.split()))


def visit(folder: Path, condition: str, touch_mib: int, asleep_s: float) -> dict:
    """One condition in one round: measure memory, sleep (or stay awake), measure again, time the next request."""
    def expect(what: str, got, wanted) -> None:
        if got != wanted:
            raise RuntimeError(f"{what} is {got!r}, not {wanted!r}")

    def last_seconds(event: str) -> float:
        events = map(json.loads, folder.with_suffix(".log").read_text().splitlines())
        return [e["seconds"] for e in events if e["event"] == event][-1]

    before = json.loads(ask(folder, "status")[0])
    expect("state before", before["state"], "awake")
    tally = int(ask(folder, "ask add 0")[0])
    row = {f"before_{k}": v for k, v in process_memory(before["pid"]).items()} | {"before_cached": cached(folder)}
    if condition != AWAKE:
        ask(folder, "sleep")
        row["save_ms"] = last_seconds("sleep_done") * 1e3
        row["cached_after_save"] = cached(folder)
    time.sleep(asleep_s)
    if condition != AWAKE:
        status = json.loads(ask(folder, "status")[0])
        expect("state after sleep", (status["state"], status["pid"]), ("asleep", None))
        expect("old process still there", Path(f"/proc/{before['pid']}").exists(), False)
    row["cached_before_request"] = cached(folder)
    answer, row["request_ms"] = ask(folder, f"ask touch {touch_mib}")
    expect("answer", answer, "ok")
    if condition != AWAKE:
        row["wake_ms"] = last_seconds("wake_done") * 1e3
    expect("wakes", json.loads(ask(folder, "status")[0])["wakes"] - before["wakes"], int(condition != AWAKE))
    expect("tally", int(ask(folder, "ask add 1")[0]), tally + 1)  # the same guest, with its memory intact
    return row


def start(folder: Path, mem_mib: int, evict: bool) -> subprocess.Popen:
    command = [sys.executable, "-m", "dinghy", "serve", "--folder", folder, "--mem", str(mem_mib),
               "--idle", "86400"]  # we say when it sleeps, not the timer
    with open(folder.with_suffix(".log"), "wb") as log:
        return subprocess.Popen(command + ["--evict"] * evict, cwd=REPO, stdin=subprocess.DEVNULL, stderr=log)


def wait_ready(folder: Path, server: subprocess.Popen) -> None:
    deadline = time.monotonic() + REPLY_S
    while '"event": "ready"' not in (text := folder.with_suffix(".log").read_text()):
        if server.poll() is not None or time.monotonic() > deadline:
            raise RuntimeError(f"the server for {folder.name} did not start:\n{text[-3000:]}")
        time.sleep(0.02)


def stop(folder: Path, server: subprocess.Popen) -> None:
    server.terminate()
    try:
        server.wait(REPLY_S)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()
        with claim(folder):  # clears what a killed server left
            pass


def measure(work: Path, rounds: int, mem_mib: int, touch_mib: int, asleep_s: float,
            save: Callable[[dict], None] = lambda row: None) -> list[dict]:
    """All rows, failed ones included. `work` must be a new folder on disk. It is removed at the end."""
    filesystem(work.parent)
    rows, servers = [], {}
    work.mkdir()
    try:
        for name, folder in (folders := {c: work / f"server-{i}" for i, c in enumerate(CONDITIONS)}).items():
            servers[name] = start(folder, mem_mib, evict=name == EVICTED)
        for name, folder in folders.items():
            wait_ready(folder, servers[name])
            ask(folder, f"ask touch {touch_mib}")
        for n in range(1, rounds + 1):
            for name in CONDITIONS[n % 3:] + CONDITIONS[:n % 3]:
                row = {"round": n, "condition": name}
                try:
                    row |= visit(folders[name], name, touch_mib, asleep_s)
                except (OSError, ValueError, LookupError, RuntimeError, subprocess.SubprocessError) as error:
                    row["error"] = f"{type(error).__name__}: {error}"
                rows.append(row)
                save(row)
    finally:
        for name, server in servers.items():
            stop(folders[name], server)
        shutil.rmtree(work)
    return rows


def before_total(row: dict) -> int:
    """RssAnon plus cached snapshot. Not RssFile: a woken VM's clean pages are the same RAM as the cached snapshot."""
    return row["before_anon"] + row["before_cached"]


def summary(rows: list[dict], rounds: int, touch_mib: int) -> str:
    def spread(chosen: list[dict], value, unit: float = 1) -> str:
        values = [(value(r) if callable(value) else r[value]) / unit for r in chosen if callable(value) or value in r]
        return f"{median(values):.1f} ({min(values):.1f} to {max(values):.1f})" if values else "none"

    failed, good = [r for r in rows if "error" in r], [r for r in rows if "error" not in r]
    later = {c: [r for r in good if r["condition"] == c and r["round"] > 1] for c in CONDITIONS}
    first = {f"{c} (round 1)": [r for r in good if r["condition"] == c and r["round"] == 1] for c in CONDITIONS}
    verdict = f"**{len(failed)} FAILED**, and are not in the figures" if failed else "none failed"
    out = [f"Measurements: {rounds * len(CONDITIONS)} planned, {len(rows)} made, {verdict}."]
    out += [f"- round {r['round']}, {r['condition']}: {' '.join(r['error'].split())}" for r in failed]
    out += ["", "Round 1 has its own rows, because its sleep is of a newly booted VM and later ones are of a woken VM.",
            "The answers use the later rounds only.", "", "## Answer", ""]
    for c in CONDITIONS:
        if not later[c] or not later[AWAKE]:
            out.append(f"- **{c}**: no answer, because there are too few good rounds.")
            continue
        base = median(r["request_ms"] for r in later[AWAKE])
        held = median(before_total(r) for r in later[AWAKE]) / MIB
        times = [r["request_ms"] for r in later[c]]
        speed = f"median {median(times):.1f} ms, slowest {max(times):.1f} ms, {len(times)} requests"
        if c == AWAKE:
            out.append(f"- **{c}**: a VM that never sleeps held {held:.0f} MiB of host memory. A request took {speed}.")
            continue
        asleep = median(r["cached_before_request"] for r in later[c]) / MIB
        change = f"{held - asleep:.0f} MiB less" if held >= asleep else f"{asleep - held:.0f} MiB MORE"
        out.append(f"- **{c}**: asleep it held {asleep:.0f} MiB, {change} than the VM that never sleeps. The next "
                   f"request took {speed}: the median is {median(times) - base:.1f} ms longer than awake.")
    out += ["", "## Time in ms: median (fastest to slowest)", "",
            "| Condition | Count | Request to first byte | Of which waking | Save |", "|---|---|---|---|---|"]
    for c, chosen in (later | first).items():
        cells = [spread(chosen, k) for k in ("request_ms", "wake_ms", "save_ms")]
        out.append(f"| {c} | {len(chosen)} | {' | '.join(cells)} |")
    out += ["", "Save is the whole sleep: write the snapshot, end the process, evict if asked. A request that arrives as it",
            "starts waits for all of it, and then for the wake.",
            "", "## Host memory in MiB: median (smallest to largest)", "",
            ("| Condition | Before: RSS | RssAnon | RssFile | Snapshot in cache | Host total "
             "| Asleep: right after the save | Asleep: just before the request |"), "|---|---|---|---|---|---|---|---|"]
    for c, chosen in (later | first).items():
        slept = [r for r in chosen if "save_ms" in r]
        cells = [spread(chosen, k, MIB)
                 for k in ("before_rss", "before_anon", "before_file", "before_cached", before_total)]
        cells += [spread(slept, k, MIB) for k in ("cached_after_save", "cached_before_request")]
        out.append(f"| {c} | {' | '.join(cells)} |")
    out += ["", "Host total = RssAnon + snapshot memory file in the page cache. RssFile is not added, because a woken VM's",
            "unchanged pages are the cached snapshot. Asleep there is no process, so the cached snapshot is the total.",
            "Each column has its own median, so a row need not add up.", ""]
    for c in (KEPT, EVICTED):
        back = spread(later[c], lambda r: before_total(r) - r["cached_before_request"], MIB)
        out.append(f"- {c}: given back compared with the same VM just before it slept: {back}. Below 0 means it took more.")
    left = [r["cached_before_request"] for r in good if r["condition"] == EVICTED]
    if left:
        out.append(f"- Eviction check: {sum(b < MIB for b in left)} of {len(left)} evicted rounds had under 1 MiB cached "
                   f"just before the wake. Most: {max(left)} bytes.")
    if swap := max((r["before_swap"] for r in good), default=0):
        out.append(f"- WARNING: up to {swap / MIB:.1f} MiB of a VM was in swap, which the totals leave out.")
    return "\n".join(out + ["", "## Limits", "", LIMITS.format(touch=touch_mib)])


def filesystem(folder: Path) -> str:
    kind, options = subprocess.run(["findmnt", "-no", "FSTYPE,OPTIONS", "-T", folder], check=True,
                                   capture_output=True, text=True).stdout.split(maxsplit=1)
    if kind in ("tmpfs", "ramfs"):
        raise RuntimeError(f"{folder} is on {kind}, which is RAM: a snapshot there would free nothing")
    compress = [o for o in options.strip().split(",") if o.startswith("compress")]
    return f"{kind}, {compress[0] if compress else 'no compression'} (from the mount options)"


def conditions(scratch: Path) -> dict:
    def run(*command) -> str:
        return subprocess.run(command, cwd=REPO, check=True, capture_output=True, text=True).stdout.strip()

    cpu = next(line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
               if line.startswith("model name"))
    changed = " with uncommitted changes" if run("git", "status", "--porcelain") else ""
    return {"Date": datetime.now().astimezone().isoformat(timespec="seconds"),
            "Commit": run("git", "rev-parse", "--short", "HEAD") + changed,
            "Command": shlex.join(["python", *sys.orig_argv[1:]]), "Kernel": platform.release(), "CPU": cpu,
            "Snapshot folder": filesystem(scratch), "Firecracker": run(FIRECRACKER, "--version").splitlines()[0]}


def load() -> str:
    return " ".join(f"{x:.2f}" for x in os.getloadavg())


def interrupted(number: int, _) -> None:
    """Leave through the `finally` that stops the servers, and let nothing interrupt that: `uv run` sends signals twice."""
    for each in (signal.SIGTERM, signal.SIGINT):
        signal.signal(each, signal.SIG_IGN)
    sys.exit(128 + number)


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m dinghy.report", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rounds", type=int, default=30, help="round 1 is reported apart, so at least 2")
    parser.add_argument("--mem", type=int, default=512, help="guest memory in MiB")
    parser.add_argument("--touch", type=int, default=50, help="MiB the guest holds, and writes again in each request")
    parser.add_argument("--asleep", type=float, default=1.0, help="seconds between the save and the next request")
    parser.add_argument("--trial", action="store_true", help="label the summary as a trial, not a result")
    args = parser.parse_args()
    if args.rounds < 2:
        parser.error("--rounds must be at least 2")
    if not ready() or not shutil.which("fincore"):
        raise SystemExit("not ready: run `uv run python setup/check.py`")
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, interrupted)
    scratch = REPO / ".scratch"
    scratch.mkdir(exist_ok=True)
    work = scratch / f"report-{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}"
    facts, load_before = conditions(scratch), load()
    with open(raw := work.with_suffix(".jsonl"), "x") as file:
        rows = measure(work, args.rounds, args.mem, args.touch, args.asleep,
                       lambda row: print(json.dumps(row), file=file, flush=True))
    facts |= {"Load average": f"{load_before} before, {load()} after (1, 5 and 15 minutes)",
              "Guest": f"{args.mem} MiB, 1 vCPU, holding {args.touch} MiB of touched memory",
              "Rounds": f"{args.rounds}, {args.asleep} s between the save and the request",
              "Raw rows": str(raw.relative_to(REPO))}
    print(f"# What sleeping gives back, and what it costs{' (TRIAL, not a result)' if args.trial else ''}\n")
    print(summary(rows, args.rounds, args.touch))
    print("\n## Conditions\n\n" + "\n".join(f"- {name}: {value}" for name, value in facts.items()))
    return 1 if any("error" in row for row in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
