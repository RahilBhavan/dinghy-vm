# Dinghy: put an idle VM to sleep and wake it on demand

An idle virtual machine keeps its memory while it waits. Dinghy saves that VM to disk, frees the memory, and brings it back when a request arrives, with the program inside still where it was. It runs your program in a [Firecracker](https://firecracker-microvm.github.io/) VM on one Linux machine, in about 1,300 lines of Python and C that are meant to be read and changed.

| A 512 MiB VM holding 50 MiB of data | Host memory held | Next request |
|---|---|---|
| Never sleeps | 98 MiB | 23 ms |
| Asleep | 52 MiB | 120 ms |
| Asleep with `--evict` | 0 MiB | 146 ms |

Medians of 29 on one laptop that was doing other work, December 24, 2026. The [report](docs/measurements/2026-12-24-changed-pages.md) has the spread, the conditions and the limits. `python -m dinghy.report` measures yours.

## Try it

You need x86_64 Linux with `/dev/kvm`, [uv](https://docs.astral.sh/uv/), gcc with a static C library, and cpio. The report and the demos also need fincore. `check.py` says what is missing and how to fix it.

```sh
git clone https://github.com/RahilBhavan/dinghy-vm && cd dinghy-vm
uv sync
uv run python setup/fetch.py      # downloads the pinned Firecracker and guest kernel
uv run python setup/check.py
uv run python -m dinghy serve --idle 5 --evict
```

In another terminal:

```sh
uv run python -m dinghy ask "add 1"     # wakes the VM if it is asleep
uv run python -m dinghy status
uv run python -m dinghy sleep           # or wake, by hand
uv run python -m dinghy stop
```

`--evict` also drops the saved VM from the host's file cache. That frees the most memory and makes the next request a little slower.

## Run your own program

Write a program that reads a line and answers with a line. Dinghy starts it once and keeps its memory through every sleep:

```sh
uv run python -m dinghy serve --app path/to/program
```

[examples/](examples/README.md) has one in C and one in Python, and says how to turn a container image into a guest.

## Make your own version

| To change | Look at |
|---|---|
| When it sleeps | `_watch_idle` in `dinghy/controller.py` |
| How it saves and wakes | `sleep` and `wake` in `dinghy/vm.py` |
| How requests arrive | `dinghy/server.py`, which could speak HTTP instead |
| What runs in the guest | `dinghy/guest/init.c` |

[CONTRIBUTING.md](CONTRIBUTING.md) lists the rules a change must not break, and the [design](docs/design.md) says why each one is there.

## Learn how it works

- [Textbook](docs/textbook/dinghy-textbook.html): six illustrated chapters, from memory pages to snapshots. Download it and open it in a browser, or read the [PDF](docs/textbook/dinghy-textbook.pdf)
- [Foundations](docs/foundations.md): the same ideas on one page
- [Demos](demos/): `demos/pages.py` shows each memory idea, and `demos/vm.py` shows them on a real VM
- [Comparison](docs/comparison.md): how this differs from Fly.io, E2B, Boat and others

## Limits

- **Not a security boundary for code from strangers.** It doesn't use Firecracker's jailer.
- One VM per run folder. No network or disk in the guest.
- It has been run on one laptop and on GitHub's Linux runners. Firecracker doesn't list that laptop's kernel (7.2) as supported.
- Saving only changed pages uses a Firecracker feature marked as a developer preview.
- If the machine or the Dinghy server stops, the VM and its memory are gone. A sleeping VM is not a backup.

It is independent work, not affiliated with Firecracker or any service it is compared with. AI agents wrote most of it, directed by [Rahil Bhavan](https://github.com/RahilBhavan), who is learning the subject by building it. [MIT licence](LICENSE).
