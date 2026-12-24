# How Dinghy compares

Read on December 24, 2026. Each linked page was opened that day. The other tools' figures are their own claims, not measurements made here, and they cover different machines, sizes and workloads, so don't rank them by speed.

| | What it is | What an idle machine keeps | What wakes it | Their stated times |
|---|---|---|---|---|
| **Dinghy** | Small open tool for learning: one Firecracker VM on your own machine, running [your program](../examples/README.md) | Memory and running programs, on local disk | A request on a Unix socket | Measured here: next request 146 ms, save 86 ms (512 MiB VM, medians, `--evict`, [report](measurements/2026-12-24-changed-pages.md)) |
| **[Fly.io suspend](https://fly.io/docs/reference/suspend-resume/)** | Hosted apps, on Firecracker | Memory and running programs, but the snapshot isn't guaranteed to last | A request through Fly's proxy, or by hand | Resume in "a few hundred ms". Machines need 2 GB of memory or less |
| **E2B** | Hosted sandboxes for AI agents | Files, memory and running programs, [until you delete it](https://docs.e2b.dev/sandbox/persistence.md) | Activity, if [auto-resume](https://docs.e2b.dev/sandbox/auto-resume.md) is on (off by default) | Pause about 4 s per GiB of memory, resume about 1 s |
| **[Koyeb Light Sleep](https://www.koyeb.com/blog/scale-to-zero-wake-vms-in-200-ms-with-light-sleep-ebpf-and-snapshots)** | Hosted apps, on Cloud Hypervisor through Kata | Memory snapshot | Network traffic, watched in the kernel with eBPF | About 200 ms |
| **[Boat](https://docs.boat.dev/llms.txt)** | Hosted Ubuntu sandboxes with SSH and Docker | The disk. Memory only if you resume within about 10 minutes, and then "usually" | You resume it | Not found on that page |
| **[AWS Lambda SnapStart](https://docs.aws.amazon.com/lambda/latest/dg/snapstart.md)** | Hosted functions, on Firecracker | One snapshot taken after startup, shared by many copies. It isn't the state of a VM that was running | An invocation | Not recorded here |
| **[Sablier](https://github.com/sablierapp/sablier)** | Open-source tool that stops idle containers on your own machines | Nothing in memory if it stops them. It can also pause or throttle them | A web request through a proxy | Not recorded here |

[Unikraft](https://unikraft.com/blog/unikraft-vs-firecracker) also sells stateful resume and says it takes under 10 ms. That is a vendor's page comparing itself with Firecracker.

## What this says about Dinghy

**The idea is not new.** Fly.io, E2B and Koyeb already sell sleep and wake with memory kept. Dinghy's value is that you can read all of it, run it on your own machine, measure it and change it.

**What it does that those pages don't describe** (which doesn't mean the products lack it):
- It reports the memory left in the host's file cache, not only the memory of the process.
- It says what happens to a request around a sleep: sent at most once, and a snapshot is never resumed twice.

**What it lacks next to all of the hosted ones:** a real operating system in the guest, networking, a disk, more than one VM, and safety for code from strangers.

**Lessons to borrow:**
- Koyeb's health checks looked like traffic, so its services never seemed idle. Dinghy will meet this once the guest has a network.
- Fly warns that open connections may drop and that the clock can lag after a resume. Dinghy corrects the clock on wake. Connections will matter in step 4.
- Boat's own documentation says "there is no pause": after about 10 minutes, a stopped sandbox loses its running programs. That is the gap Dinghy explores.
