# Design

## The question

How much host memory does sleeping an idle VM give back, and what does it cost the next request?

**Answer so far:** a VM that held 98 MiB awake held 0 MiB asleep, if its snapshot is also dropped from the file cache (`--evict`), and 52 MiB if not. The next request then took 146 ms instead of 23 ms with `--evict`, or 120 ms without (medians of 29). Measured with `python -m dinghy.report` on box, December 24, 2026, load average 12 before and 10 after. [Full report](measurements/2026-12-24-changed-pages.md). [How other tools compare](comparison.md).

The [first version](measurements/2026-12-24-sleep.md) saved every page. Without `--evict` it held 512 MiB asleep, more than an awake VM.

## Build order

Steps 1 to 3 were built on December 24, 2026, in `dinghy/`. Steps 4 and 5 are not started.

Each step needs the lessons listed, and ends with something that can be checked.

| Step | Build | Lessons | Done when |
|---|---|---|---|
| 1 | Start one VM, run a command in it, remove it | 1, 4 | 100 rounds leave no process, socket or file behind, and neither does a boot that fails |
| 2 | Sleep and wake by hand | 2, 3, 5 | A running counter continues after its VM process is gone and replaced |
| 3 | Sleep when idle, wake on request | 6 | A request to a sleeping VM gets the right answer, two requests at once cause one wake, and a report says how much memory came back and how long the first answer took |
| 4 | A full Ubuntu guest with SSH and limited internet access | 5, and one on networking that is not written yet | The guest reaches the internet but not the home network, other private networks or the host |
| 5 | Forks: several VMs from one snapshot | 3, 5 | Forks share clean pages, have separate disks and get different random numbers from the guest kernel |

Step 3 answers the question. Steps 4 and 5 are only worth doing if that answer is good.

`tests/leftovers.py` is the check for step 1.

## Decisions so far

| Decision | Why |
|---|---|
| Firecracker runs the VMs | It already does snapshots with on-demand loading, and an earlier project had tested code for it. Writing a hypervisor is a different project. |
| Python first | The time should go into page faults and disk reads, not Python. That is an expectation to measure, not a result. |
| Blood is a later option | It is pre-alpha and its first public commit was in December 2026. Port one part if measurements show that part is slow. |
| Your program is one line in, one line out | Any language can do it, and it needs no network. Its memory is what the sleep keeps. |
| Tiny guest first | It has no disk or network, so memory is the only thing changing. |
| A request reaches the guest at most once | Sending it again after a lost answer could run it twice. The caller gets an error instead. |
| Load paused, mark the snapshot used, then resume | A crash in between loses the VM but can never run one snapshot twice. |
| Idle means no request in flight and a fixed quiet time | A long request can use no CPU, so CPU use would mislead. |
| Report memory with and without the file cache | Counting only the process hides the 512 MiB left in the cache. |
| Save only the pages the guest wrote | A first save skips memory that was never touched. Later saves start from a copy of the last snapshot, which Btrfs makes without copying the data. Firecracker calls this kind of snapshot a developer preview, so a test compares it with a full one, page by page. |
| Let KVM record the writes | Firecracker's other method misses pages that are in swap, and box uses swap. |
| After a failed save, the next one is full | Reading KVM's record clears it, so a second partial save could miss pages. |
| One machine, no public endpoint | It isn't hardened for code from strangers. |

## Known so far

- **Sleeping moves memory before it frees it.** A VM given 512 MiB held 98 MiB on the host. Right after it was saved and its process ended, the host's file cache held between 69 and 512 MiB of its 512 MiB snapshot file (69, 260, 472 and 512). Why it varies so much is not known. Linux can take that memory back once it is written to disk, but a report that counts only the process will claim too much. Measured with `uv run python demos/vm.py sleep`, four runs on box, December 23, 2026, with other work running (load average 11.6 before the first three, not recorded for the 69).
- **Save and wake work on this machine's kernel, which Firecracker doesn't list.** Firecracker 1.18 [supports host kernels](https://github.com/firecracker-microvm/firecracker/blob/v1.18.0/docs/kernel-policy.md) 5.10, 6.1 and 6.18. Box runs 7.2.15, and `tests/test_vm.py` passes there (December 23, 2026).
- **A woken VM needs a new file for its next save.** Saving [overwrites an existing file](https://github.com/firecracker-microvm/firecracker/blob/v1.18.0/docs/snapshotting/snapshot-support.md), and a woken VM is still reading its memory from the old one.

- **Saving only written pages made saves much faster.** Alternating runs of old and new code, 7 later rounds each: the median save with `--evict` took 2826 and 1385 ms before, 83 and 78 ms after. Measured December 24, 2026 on box, load average falling from 45 to 11.
- **A woken VM can hold more than one that never slept:** 161 MiB against 98 MiB with `--evict`, counting the snapshot pages read back into the cache (the full report above).

## Open questions

- What are the times on a quiet machine, and with memory that doesn't compress as well as the test guest's?
- Which signals count as idle for an AI agent that is waiting on a model?
- How long may a request wait? It arrives on the controller's Unix socket, and today nothing limits the wait for a save.
- How often is a snapshot still in the page cache when the VM wakes?
