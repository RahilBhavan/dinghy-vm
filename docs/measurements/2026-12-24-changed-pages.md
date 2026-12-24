# What sleeping gives back, and what it costs

Measurements: 90 planned, 90 made, none failed.

Round 1 has its own rows, because its sleep is of a newly booted VM and later ones are of a woken VM.
The answers use the later rounds only.

## Answer

- **awake**: a VM that never sleeps held 98 MiB of host memory. A request took median 22.7 ms, slowest 35.8 ms, 29 requests.
- **asleep, cache kept**: asleep it held 52 MiB, 46 MiB less than the VM that never sleeps. The next request took median 119.5 ms, slowest 369.3 ms, 29 requests: the median is 96.7 ms longer than awake.
- **asleep, evicted**: asleep it held 0 MiB, 98 MiB less than the VM that never sleeps. The next request took median 145.8 ms, slowest 342.0 ms, 29 requests: the median is 123.0 ms longer than awake.

## Time in ms: median (fastest to slowest)

| Condition | Count | Request to first byte | Of which waking | Save |
|---|---|---|---|---|
| awake | 29 | 22.7 (20.5 to 35.8) | none | none |
| asleep, cache kept | 29 | 119.5 (91.9 to 369.3) | 48.9 (26.9 to 293.7) | 94.1 (62.3 to 805.0) |
| asleep, evicted | 29 | 145.8 (111.6 to 342.0) | 54.9 (36.2 to 192.8) | 85.9 (68.7 to 350.4) |
| awake (round 1) | 1 | 29.3 (29.3 to 29.3) | none | none |
| asleep, cache kept (round 1) | 1 | 81.8 (81.8 to 81.8) | 11.9 (11.9 to 11.9) | 100.5 (100.5 to 100.5) |
| asleep, evicted (round 1) | 1 | 134.6 (134.6 to 134.6) | 50.3 (50.3 to 50.3) | 81.8 (81.8 to 81.8) |

Save is the whole sleep: write the snapshot, end the process, evict if asked. A request that arrives as it
starts waits for all of it, and then for the wake.

## Host memory in MiB: median (smallest to largest)

| Condition | Before: RSS | RssAnon | RssFile | Snapshot in cache | Host total | Asleep: right after the save | Asleep: just before the request |
|---|---|---|---|---|---|---|---|
| awake | 100.2 (100.1 to 100.3) | 97.6 (97.4 to 97.7) | 2.7 (2.7 to 2.7) | 0.0 (0.0 to 0.0) | 97.6 (97.4 to 97.7) | none | none |
| asleep, cache kept | 65.4 (65.1 to 73.5) | 52.4 (52.3 to 53.0) | 13.1 (12.8 to 20.6) | 105.3 (97.3 to 109.8) | 157.9 (149.7 to 162.1) | 51.9 (51.8 to 52.5) | 51.9 (51.8 to 52.5) |
| asleep, evicted | 66.2 (66.1 to 66.9) | 52.4 (52.3 to 52.9) | 13.9 (13.7 to 14.1) | 108.5 (106.4 to 109.5) | 160.8 (158.7 to 162.4) | 0.0 (0.0 to 0.0) | 0.0 (0.0 to 0.0) |
| awake (round 1) | 98.5 (98.5 to 98.5) | 95.8 (95.8 to 95.8) | 2.7 (2.7 to 2.7) | 0.0 (0.0 to 0.0) | 95.8 (95.8 to 95.8) | none | none |
| asleep, cache kept (round 1) | 98.5 (98.5 to 98.5) | 95.8 (95.8 to 95.8) | 2.7 (2.7 to 2.7) | 0.0 (0.0 to 0.0) | 95.8 (95.8 to 95.8) | 95.4 (95.4 to 95.4) | 95.4 (95.4 to 95.4) |
| asleep, evicted (round 1) | 97.9 (97.9 to 97.9) | 95.3 (95.3 to 95.3) | 2.6 (2.6 to 2.6) | 0.0 (0.0 to 0.0) | 95.3 (95.3 to 95.3) | 0.0 (0.0 to 0.0) | 0.0 (0.0 to 0.0) |

Host total = RssAnon + snapshot memory file in the page cache. RssFile is not added, because a woken VM's
unchanged pages are the cached snapshot. Asleep there is no process, so the cached snapshot is the total.
Each column has its own median, so a row need not add up.

- asleep, cache kept: given back compared with the same VM just before it slept: 105.8 (97.8 to 110.2). Below 0 means it took more.
- asleep, evicted: given back compared with the same VM just before it slept: 160.8 (158.7 to 162.4). Below 0 means it took more.
- Eviction check: 30 of 30 evicted rounds had under 1 MiB cached just before the wake. Most: 0 bytes.

## Limits

- Left out of the host total: page tables, KVM's own records, the Firecracker program (part of RssFile), the snapshot's
  small state file, anything in swap, and the Python server, which stays while the VM sleeps.
- Cached snapshot pages are RAM in use, but Linux can take them back when something else needs them, so "cache kept"
  means nobody dropped it, not that all of it is still there. The table shows how much was.
- The request is `touch 50`: the guest frees its 50 MiB and writes one byte in every page of a new 50 MiB.
  So it uses many pages, but it never reads back what the guest had stored.
- Those pages are almost all zeros, which compress very well. On a compressing file system, real data may take longer
  to save, and to read back after eviction.
- One guest program with no disk or network, one machine, one run.

## Conditions

- Date: 2026-12-24T07:29:14-05:00
- Commit: 380e69a
- Command: python -m dinghy.report
- Kernel: 7.2.15-4-omarchy
- CPU: AMD Ryzen 9 8940HX with Radeon Graphics
- Snapshot folder: btrfs, compress=zstd:3 (from the mount options)
- Firecracker: Firecracker v1.18.0
- Load average: 12.42 24.24 24.50 before, 10.40 20.46 23.14 after (1, 5 and 15 minutes)
- Guest: 512 MiB, 1 vCPU, holding 50 MiB of touched memory
- Rounds: 30, 1.0 s between the save and the request
- Raw rows: [2026-12-24-changed-pages.jsonl](2026-12-24-changed-pages.jsonl)
